use crate::{NetworkError, wire};
use serde::{Deserialize, Serialize};
use std::collections::hash_map::Entry;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{self, Read};
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime};

const PERSIST_RETRY_INTERVAL: Duration = Duration::from_secs(30);

// The decoder checks the frame length only after reading. Bound the read
// itself and keep one extra byte so an oversized file cannot be truncated
// to a valid-looking prefix, even if it grows while being read.
fn read_peer_cache(reader: impl Read) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader
        .take(wire::MAX_PEER_STORE_LEN as u64 + 1)
        .read_to_end(&mut bytes)?;
    Ok(bytes)
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
struct PeerRecord {
    addr: SocketAddr,
    last_updated: SystemTime,
    last_connected: Option<SystemTime>,
}

#[derive(Clone, Debug)]
pub struct PeerStoreConfig {
    pub path: PathBuf,
    pub ttl: Duration,
    pub max_entries: usize,
}

impl Default for PeerStoreConfig {
    fn default() -> Self {
        Self {
            path: PathBuf::from("p2p_peers.bin"),
            ttl: Duration::from_secs(24 * 60 * 60),
            max_entries: 512,
        }
    }
}

impl PeerStoreConfig {
    pub fn with_path(path: impl AsRef<Path>) -> Self {
        Self {
            path: path.as_ref().to_path_buf(),
            ..Self::default()
        }
    }
}

#[derive(Debug)]
pub struct PeerStore {
    config: PeerStoreConfig,
    entries: HashMap<SocketAddr, PeerRecord>,
    dirty: bool,
    retry_after: Option<Instant>,
}

impl PeerStore {
    pub fn new(config: PeerStoreConfig) -> Self {
        Self {
            config,
            entries: HashMap::new(),
            dirty: false,
            retry_after: None,
        }
    }

    pub fn addresses(&self) -> Vec<SocketAddr> {
        let mut records: Vec<_> = self.entries.values().collect();
        records.sort_by(|a, b| {
            b.last_connected
                .cmp(&a.last_connected)
                .then_with(|| a.addr.cmp(&b.addr))
        });
        records.into_iter().map(|record| record.addr).collect()
    }

    /// A disconnect can refresh the cache entry without refreshing its last
    /// successful outbound connection. Referral queries check that success
    /// itself, without pruning or writing the store.
    pub(crate) fn recent_connections(
        &self,
        now: SystemTime,
    ) -> impl Iterator<Item = (SocketAddr, SystemTime)> + '_ {
        self.entries.values().filter_map(move |record| {
            let connected = record.last_connected?;
            let age = now.duration_since(connected).ok()?;
            (age <= self.config.ttl).then_some((record.addr, connected))
        })
    }

    pub(crate) fn has_recent_connection(&self, addr: &SocketAddr, now: SystemTime) -> bool {
        self.entries
            .get(addr)
            .and_then(|entry| entry.last_connected)
            .and_then(|time| now.duration_since(time).ok())
            .is_some_and(|age| age <= self.config.ttl)
    }

    /// Load this advisory reconnect cache. Unreadable or corrupt cache data
    /// must not prevent discovery from configured seeds.
    pub fn load(&mut self) {
        let bytes = match fs::File::open(&self.config.path).and_then(read_peer_cache) {
            Ok(bytes) => bytes,
            Err(err) => {
                if err.kind() != std::io::ErrorKind::NotFound {
                    tracing::warn!(path = %self.config.path.display(), error = %err, "could not read peer cache; using in-memory contacts");
                }
                return;
            }
        };
        match wire::decode::<Vec<PeerRecord>>(&bytes, wire::MAX_PEER_STORE_LEN) {
            Ok(records) => {
                // Older stores also held unverified announcements. Drop those
                // before deduplication and capacity selection so they cannot
                // displace successes or re-enter discovery after a restart.
                let decoded_count = records.len();
                self.entries = records
                    .into_iter()
                    .filter(|record| record.last_connected.is_some())
                    .map(|record| (record.addr, record))
                    .collect();
                self.prune_stale();
                self.enforce_max_entries();
                if self.entries.len() != decoded_count {
                    self.mark_dirty();
                }
            }
            Err(_) => {
                let corrupt_path = self.config.path.with_extension("corrupt");
                if let Err(err) = fs::rename(&self.config.path, corrupt_path) {
                    tracing::warn!(path = %self.config.path.display(), error = %err, "could not quarantine corrupt peer cache");
                }
                self.entries.clear();
            }
        }
    }

    /// Record an admitted outbound connection to this listening endpoint.
    pub fn record_connected(&mut self, addr: SocketAddr) {
        let now = SystemTime::now();
        let mut changed = self.prune_stale();

        match self.entries.entry(addr) {
            Entry::Vacant(entry) => {
                entry.insert(PeerRecord {
                    addr,
                    last_updated: now,
                    last_connected: Some(now),
                });
                changed = true;
            }
            Entry::Occupied(mut entry) => {
                let record = entry.get_mut();
                if record.last_updated != now {
                    record.last_updated = now;
                    changed = true;
                }
                if record.last_connected != Some(now) {
                    record.last_connected = Some(now);
                    changed = true;
                }
            }
        }

        let capped = self.enforce_max_entries();
        if changed || capped {
            self.mark_dirty();
        }
    }

    pub fn record_disconnected(&mut self, addr: SocketAddr) {
        // Only an outbound success can create a persistent record.
        if !self.entries.contains_key(&addr) {
            return;
        }
        let mut changed = self.prune_stale();
        let now = SystemTime::now();
        if let Some(record) = self.entries.get_mut(&addr)
            && record.last_updated != now
        {
            record.last_updated = now;
            changed = true;
        }
        if changed {
            self.mark_dirty();
        }
    }

    pub fn remove_addresses(&mut self, addrs: impl IntoIterator<Item = SocketAddr>) {
        let mut changed = false;
        for addr in addrs {
            changed |= self.entries.remove(&addr).is_some();
        }
        if changed {
            self.mark_dirty();
        }
    }

    pub fn recent_connected_peers(
        &mut self,
        limit: usize,
        exclude: &HashSet<SocketAddr>,
    ) -> Vec<SocketAddr> {
        let pruned = self.prune_stale();
        if pruned {
            self.mark_dirty();
        }

        let mut entries: Vec<_> = self
            .entries
            .values()
            .filter(|entry| entry.last_connected.is_some())
            .filter(|entry| !exclude.contains(&entry.addr))
            .cloned()
            .collect();

        entries.sort_by(|a, b| {
            b.last_connected
                .cmp(&a.last_connected)
                .then_with(|| a.addr.cmp(&b.addr))
        });

        entries
            .into_iter()
            .take(limit)
            .map(|entry| entry.addr)
            .collect()
    }

    fn prune_stale(&mut self) -> bool {
        let now = SystemTime::now();
        let ttl = self.config.ttl;
        let before = self.entries.len();

        self.entries
            .retain(|_, entry| match now.duration_since(entry.last_updated) {
                Ok(age) => age <= ttl,
                Err(_) => true,
            });

        before != self.entries.len()
    }

    fn enforce_max_entries(&mut self) -> bool {
        if self.entries.len() <= self.config.max_entries {
            return false;
        }

        let mut records: Vec<_> = self.entries.values().cloned().collect();
        records.sort_by(|a, b| {
            b.last_connected
                .cmp(&a.last_connected)
                .then_with(|| a.addr.cmp(&b.addr))
        });

        records.truncate(self.config.max_entries);
        let allowed: HashSet<_> = records.into_iter().map(|record| record.addr).collect();
        let before = self.entries.len();
        self.entries.retain(|addr, _| allowed.contains(addr));
        before != self.entries.len()
    }

    fn mark_dirty(&mut self) {
        self.dirty = true;
        self.retry_pending();
    }

    /// Best-effort persistence of the latest bounded, in-memory cache. Called
    /// on mutations and the existing P2P heartbeat so a single failed write
    /// recovers even without another connection change.
    pub(crate) fn retry_pending(&mut self) {
        self.retry_pending_at(Instant::now());
    }

    fn retry_pending_at(&mut self, now: Instant) {
        if !self.dirty || self.retry_after.is_some_and(|deadline| now < deadline) {
            return;
        }
        match self.persist() {
            Ok(()) => {
                self.dirty = false;
                self.retry_after = None;
            }
            Err(err) => {
                // Preserve the authenticated contacts, ordering and limits in
                // memory. Retry the latest snapshot instead of queueing writes.
                self.retry_after = Some(now + PERSIST_RETRY_INTERVAL);
                tracing::warn!(path = %self.config.path.display(), error = %err,
                    "could not persist peer cache; continuing P2P and retrying");
            }
        }
    }

    fn persist(&self) -> Result<(), NetworkError> {
        if let Some(parent) = self.config.path.parent()
            && !parent.as_os_str().is_empty()
        {
            fs::create_dir_all(parent)?;
        }
        let tmp_path = self.config.path.with_extension("tmp");
        let data = wire::encode(
            &self.entries.values().cloned().collect::<Vec<_>>(),
            wire::MAX_PEER_STORE_LEN,
        )?;
        fs::write(&tmp_path, data)?;
        fs::rename(tmp_path, &self.config.path)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde::Deserialize;
    use std::time::Duration;

    fn temp_path(name: &str) -> PathBuf {
        let mut path = std::env::temp_dir();
        path.push(format!("{}_{}", name, uuid()));
        path
    }

    #[test]
    fn addresses_are_ordered_by_success_recency_independent_of_disconnects() {
        let mut store = PeerStore::new(PeerStoreConfig::with_path(temp_path("ordered-addresses")));
        let earlier = addr_for_peer_id(1);
        let newer = addr_for_peer_id(2);
        let base = SystemTime::UNIX_EPOCH;
        for (addr, connected, updated) in [(earlier, 1, 4), (newer, 2, 3)] {
            store.entries.insert(
                addr,
                PeerRecord {
                    addr,
                    last_updated: base + Duration::from_secs(updated),
                    last_connected: Some(base + Duration::from_secs(connected)),
                },
            );
        }
        assert_eq!(store.addresses(), [newer, earlier]);
    }

    fn uuid() -> String {
        format!("{:x}", rand::random::<u64>())
    }

    #[test]
    fn referral_freshness_uses_success_time_even_when_entry_was_refreshed() {
        let ttl = Duration::from_secs(60);
        let now = SystemTime::UNIX_EPOCH + ttl * 2;
        let mut store = PeerStore::new(PeerStoreConfig {
            path: temp_path("referral-age"),
            ttl,
            max_entries: 4,
        });
        for (port, last_connected) in [
            (8001, Some(now - ttl)),
            (8002, Some(now - ttl - Duration::from_secs(1))),
            (8003, None),
            (8004, Some(now + Duration::from_secs(1))),
        ] {
            let addr = SocketAddr::from(([8, 8, 8, 8], port));
            store.entries.insert(
                addr,
                PeerRecord {
                    addr,
                    last_updated: now,
                    last_connected,
                },
            );
        }

        assert_eq!(
            store.recent_connections(now).collect::<Vec<_>>(),
            vec![(SocketAddr::from(([8, 8, 8, 8], 8001)), now - ttl)]
        );
        assert_eq!(store.entries.len(), 4);
        assert!(!store.config.path.exists());
    }

    #[derive(Deserialize)]
    struct LeanPeerStoreCapacityVectorFile {
        schema_version: u32,
        default_max_peer_store_entries: usize,
        capacity_cases: Vec<LeanPeerStoreCapacityCase>,
    }

    #[derive(Deserialize)]
    struct LeanPeerStoreCapacityCase {
        name: String,
        max_entries: usize,
        entry_ids_by_recency: Vec<u16>,
        expected_retained_ids: Vec<u16>,
        expected_dropped_ids: Vec<u16>,
        expected_retained_count: usize,
        expected_dropped_count: usize,
        expected_changed: bool,
        expected_count_within_max: bool,
        expected_retained_is_recency_prefix: bool,
        expected_dropped_ids_absent: bool,
    }

    fn addr_for_peer_id(id: u16) -> SocketAddr {
        format!("127.0.0.1:{}", 10_000u32 + u32::from(id))
            .parse()
            .expect("test peer addr")
    }

    fn store_with_recency_order(case: &LeanPeerStoreCapacityCase) -> PeerStore {
        let path = temp_path(&format!("peer_store_capacity_{}", case.name));
        let mut store = PeerStore::new(PeerStoreConfig {
            path,
            ttl: Duration::from_secs(60),
            max_entries: case.max_entries,
        });
        let base_time = SystemTime::UNIX_EPOCH + Duration::from_secs(1_700_000_000);
        let entry_count = case.entry_ids_by_recency.len();

        for (idx, id) in case.entry_ids_by_recency.iter().enumerate() {
            let timestamp = base_time + Duration::from_secs((entry_count - idx) as u64);
            let addr = addr_for_peer_id(*id);
            store.entries.insert(
                addr,
                PeerRecord {
                    addr,
                    last_updated: timestamp,
                    last_connected: Some(timestamp),
                },
            );
        }

        store
    }

    #[test]
    fn peer_cache_bounds_reads_and_quarantines_oversized_files() {
        let size = wire::MAX_PEER_STORE_LEN;
        let mut source = io::Cursor::new(vec![0_u8; size + 128]);
        assert_eq!(read_peer_cache(&mut source).unwrap().len(), size + 1);
        assert_eq!(source.position(), (size + 1) as u64);

        let dir = temp_path("peer-cache-oversize");
        fs::create_dir(&dir).unwrap();
        let path = dir.join("peers.bin");
        let config = PeerStoreConfig::with_path(&path);
        let mut store = PeerStore::new(config.clone());
        store.record_connected(addr_for_peer_id(1));
        let file_len = (size + 128) as u64;
        fs::OpenOptions::new()
            .write(true)
            .open(&path)
            .unwrap()
            .set_len(file_len)
            .unwrap();
        store.load();
        assert!(store.addresses().is_empty());
        assert_eq!(
            fs::metadata(path.with_extension("corrupt")).unwrap().len(),
            file_len
        );
        store.record_connected(addr_for_peer_id(2));
        let mut reopened = PeerStore::new(config);
        reopened.load();
        assert_eq!(reopened.addresses(), vec![addr_for_peer_id(2)]);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn peer_cache_write_failure_keeps_latest_memory_and_retries_after_cooldown() {
        let dir = temp_path("peer-cache-retry");
        fs::create_dir(&dir).unwrap();
        let path = dir.join("peers.bin");
        let config = PeerStoreConfig {
            path: path.clone(),
            max_entries: 2,
            ..Default::default()
        };
        let mut store = PeerStore::new(config.clone());
        let first = addr_for_peer_id(10);
        let second = addr_for_peer_id(11);
        let unknown = addr_for_peer_id(12);
        store.record_connected(first);
        let original = fs::read(&path).unwrap();

        // A directory at the temporary filename makes writes fail on all
        // platforms, including when tests are run with elevated privileges.
        let blocked = path.with_extension("tmp");
        fs::create_dir(&blocked).unwrap();
        store.record_connected(second);
        assert!(store.dirty);
        let retry_at = store.retry_after.expect("failed write scheduled retry");
        let last_success = store.entries[&second].last_connected;
        store.record_disconnected(second);
        store.record_disconnected(unknown);
        store.remove_addresses([first]);
        assert_eq!(store.addresses(), vec![second]);
        assert_eq!(
            store.recent_connected_peers(2, &HashSet::new()),
            vec![second]
        );
        assert_eq!(store.entries[&second].last_connected, last_success);
        assert_eq!(store.retry_after, Some(retry_at));
        assert_eq!(fs::read(&path).unwrap(), original);

        fs::remove_dir(&blocked).unwrap();
        store.retry_pending_at(retry_at - Duration::from_millis(1));
        assert!(store.dirty, "retry not allowed before cooldown");
        assert_eq!(fs::read(&path).unwrap(), original);
        store.retry_pending_at(retry_at);
        assert!(!store.dirty);
        assert!(store.retry_after.is_none());
        let mut reopened = PeerStore::new(config);
        reopened.load();
        assert_eq!(reopened.addresses(), vec![second]);
        assert_eq!(reopened.entries[&second].last_connected, last_success);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn peer_cache_failed_startup_rewrite_still_filters_old_entries() {
        let dir = temp_path("peer-cache-startup-rewrite");
        fs::create_dir(&dir).unwrap();
        let path = dir.join("peers.bin");
        let config = PeerStoreConfig::with_path(&path);
        let success = addr_for_peer_id(21);
        let unverified = addr_for_peer_id(22);
        let now = SystemTime::now();
        let records = vec![
            PeerRecord {
                addr: success,
                last_updated: now,
                last_connected: Some(now),
            },
            PeerRecord {
                addr: unverified,
                last_updated: now,
                last_connected: None,
            },
        ];
        let original = wire::encode(&records, wire::MAX_PEER_STORE_LEN).unwrap();
        fs::write(&path, &original).unwrap();
        let blocked = path.with_extension("tmp");
        fs::create_dir(&blocked).unwrap();

        let mut store = PeerStore::new(config.clone());
        store.load();
        assert_eq!(store.addresses(), vec![success]);
        assert_eq!(
            store.recent_connected_peers(10, &HashSet::new()),
            vec![success]
        );
        assert!(store.dirty);
        assert_eq!(fs::read(&path).unwrap(), original);
        fs::remove_dir(&blocked).unwrap();
        store.retry_pending_at(store.retry_after.unwrap());
        assert!(!store.dirty);
        let persisted: Vec<PeerRecord> =
            wire::decode(&fs::read(&path).unwrap(), wire::MAX_PEER_STORE_LEN).unwrap();
        assert_eq!(persisted.len(), 1);
        assert_eq!(persisted[0].addr, success);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn persists_and_prunes_by_ttl() {
        let path = temp_path("peer_store");
        let mut store = PeerStore::new(PeerStoreConfig {
            path: path.clone(),
            ttl: Duration::from_secs(5),
            max_entries: 16,
        });

        let active: SocketAddr = "127.0.0.1:9001".parse().unwrap();
        let stale: SocketAddr = "127.0.0.1:9002".parse().unwrap();

        store.record_connected(active);
        store.record_connected(stale);

        // Force the stale entry to age out on reload.
        let now = SystemTime::now();
        if let Some(entry) = store.entries.get_mut(&stale) {
            entry.last_updated = now - Duration::from_secs(2);
            entry.last_connected = Some(entry.last_updated);
        }
        if let Some(entry) = store.entries.get_mut(&active) {
            entry.last_updated = now;
            entry.last_connected = Some(now);
        }
        store.persist().unwrap();

        let mut reloaded = PeerStore::new(PeerStoreConfig {
            path: path.clone(),
            ttl: Duration::from_secs(1),
            max_entries: 16,
        });
        reloaded.load();

        assert!(reloaded.entries.contains_key(&active));
        assert!(!reloaded.entries.contains_key(&stale));
    }

    #[test]
    fn lean_generated_peer_store_capacity_vectors_match_production() {
        let Ok(path) = std::env::var("HEGEMON_LEAN_PEER_STORE_CAPACITY_ADMISSION_VECTORS") else {
            eprintln!("skipping Lean peer-store capacity vectors; env var not set");
            return;
        };
        let contents =
            std::fs::read_to_string(path).expect("read Lean peer-store capacity vectors");
        let vectors: LeanPeerStoreCapacityVectorFile =
            serde_json::from_str(&contents).expect("parse Lean peer-store capacity vectors");
        assert_eq!(vectors.schema_version, 1);
        assert_eq!(
            vectors.default_max_peer_store_entries,
            PeerStoreConfig::default().max_entries,
            "default peer-store cap drifted from Lean"
        );

        for case in &vectors.capacity_cases {
            let mut store = store_with_recency_order(case);
            let changed = store.enforce_max_entries();
            assert_eq!(changed, case.expected_changed, "{}", case.name);
            assert_eq!(
                store.entries.len(),
                case.expected_retained_count,
                "{} retained count",
                case.name
            );
            assert_eq!(
                store.entries.len() <= case.max_entries,
                case.expected_count_within_max,
                "{} retained count within max",
                case.name
            );

            let retained: HashSet<_> = store.entries.keys().copied().collect();
            let actual_retained_ids_by_recency: Vec<_> = case
                .entry_ids_by_recency
                .iter()
                .copied()
                .filter(|id| retained.contains(&addr_for_peer_id(*id)))
                .collect();
            let actual_dropped_ids_by_recency: Vec<_> = case
                .entry_ids_by_recency
                .iter()
                .copied()
                .filter(|id| !retained.contains(&addr_for_peer_id(*id)))
                .collect();
            assert_eq!(
                actual_retained_ids_by_recency, case.expected_retained_ids,
                "{} retained recency prefix",
                case.name
            );
            assert_eq!(
                actual_dropped_ids_by_recency, case.expected_dropped_ids,
                "{} dropped recency suffix",
                case.name
            );
            assert_eq!(
                actual_dropped_ids_by_recency.len(),
                case.expected_dropped_count,
                "{} dropped count",
                case.name
            );
            assert_eq!(
                case.entry_ids_by_recency
                    .iter()
                    .take(case.expected_retained_ids.len())
                    .copied()
                    .collect::<Vec<_>>()
                    == case.expected_retained_ids,
                case.expected_retained_is_recency_prefix,
                "{} retained prefix expectation",
                case.name
            );
            for id in &case.expected_retained_ids {
                assert!(
                    retained.contains(&addr_for_peer_id(*id)),
                    "{} retained expected peer {id}",
                    case.name
                );
            }
            for id in &case.expected_dropped_ids {
                assert!(
                    !retained.contains(&addr_for_peer_id(*id)),
                    "{} dropped overflow peer {id}",
                    case.name
                );
            }
            assert_eq!(
                case.expected_dropped_ids
                    .iter()
                    .all(|id| !retained.contains(&addr_for_peer_id(*id))),
                case.expected_dropped_ids_absent,
                "{} dropped ids absent expectation",
                case.name
            );
        }
    }

    #[test]
    fn returns_recent_peers_in_order_with_limit() {
        let path = temp_path("peer_store_recent");
        let mut store = PeerStore::new(PeerStoreConfig {
            path,
            ttl: Duration::from_secs(60),
            max_entries: 10,
        });

        let base_time = SystemTime::now();
        let addrs: Vec<SocketAddr> = (0..6)
            .map(|i| format!("127.0.0.1:9{:03}", i).parse().unwrap())
            .collect();

        for (i, addr) in addrs.iter().enumerate() {
            store.entries.insert(
                *addr,
                PeerRecord {
                    addr: *addr,
                    last_updated: base_time + Duration::from_secs(i as u64),
                    last_connected: Some(base_time + Duration::from_secs(i as u64)),
                },
            );
        }

        let exclude: HashSet<_> = [addrs[1]].into_iter().collect();
        let recent = store.recent_connected_peers(5, &exclude);

        // Should skip excluded, take most recent first, and cap at 5 entries.
        assert_eq!(recent.len(), 5);
        assert_eq!(recent[0], addrs[5]);
        assert_eq!(recent[1], addrs[4]);
        assert_eq!(recent[2], addrs[3]);
        assert_eq!(recent[3], addrs[2]);
        assert_eq!(recent[4], addrs[0]);
    }

    #[test]
    fn disconnect_does_not_promote_failed_endpoint_or_erase_success_recency() {
        let path = temp_path("peer_store_disconnect_recency");
        let mut store = PeerStore::new(PeerStoreConfig {
            path,
            ttl: Duration::from_secs(60),
            max_entries: 10,
        });
        let connected: SocketAddr = "127.0.0.1:9050".parse().unwrap();
        let failed: SocketAddr = "127.0.0.1:9051".parse().unwrap();
        let connected_at = SystemTime::now() - Duration::from_secs(10);

        store.entries.insert(
            connected,
            PeerRecord {
                addr: connected,
                last_updated: connected_at,
                last_connected: Some(connected_at),
            },
        );

        store.record_disconnected(connected);
        store.record_disconnected(failed);

        assert_eq!(
            store.entries[&connected].last_connected,
            Some(connected_at),
            "disconnect bookkeeping must preserve the last successful connection time"
        );
        assert!(!store.entries.contains_key(&failed));
        assert_eq!(
            store.recent_connected_peers(10, &HashSet::new()),
            vec![connected],
            "never-connected endpoints stay out of persistent reconnect targets"
        );
    }

    #[test]
    fn enforce_max_entries_retains_newest_connected_peers() {
        let path = temp_path("peer_store_capacity_connected");
        let mut store = PeerStore::new(PeerStoreConfig {
            path,
            ttl: Duration::from_secs(60),
            max_entries: 3,
        });

        let base_time = SystemTime::now();
        let addrs: Vec<SocketAddr> = (0..6)
            .map(|i| format!("127.0.0.1:91{:02}", i).parse().unwrap())
            .collect();

        for (i, addr) in addrs.iter().enumerate() {
            let timestamp = base_time + Duration::from_secs(i as u64);
            store.entries.insert(
                *addr,
                PeerRecord {
                    addr: *addr,
                    last_updated: timestamp,
                    last_connected: Some(timestamp),
                },
            );
        }

        assert!(store.enforce_max_entries());
        assert_eq!(store.entries.len(), 3);
        assert!(store.entries.contains_key(&addrs[5]));
        assert!(store.entries.contains_key(&addrs[4]));
        assert!(store.entries.contains_key(&addrs[3]));
        assert!(!store.entries.contains_key(&addrs[2]));
        assert!(!store.entries.contains_key(&addrs[1]));
        assert!(!store.entries.contains_key(&addrs[0]));
    }

    #[test]
    fn unknown_disconnect_neither_creates_disk_state_nor_evicts_a_success() {
        let path = temp_path("peer_store_unknown_disconnect");
        let mut store = PeerStore::new(PeerStoreConfig {
            path: path.clone(),
            ttl: Duration::from_secs(60),
            max_entries: 1,
        });
        store.record_disconnected(addr_for_peer_id(1));
        assert!(!path.exists());
        let verified = addr_for_peer_id(2);
        store.record_connected(verified);
        let bytes = fs::read(&path).unwrap();
        for id in 3..=40 {
            store.record_disconnected(addr_for_peer_id(id));
        }
        assert_eq!(store.addresses(), [verified]);
        assert_eq!(fs::read(&path).unwrap(), bytes);
    }

    #[test]
    fn record_connected_enforces_max_entries_before_persisting() {
        let path = temp_path("peer_store_connected_cap");
        let mut store = PeerStore::new(PeerStoreConfig {
            path: path.clone(),
            ttl: Duration::from_secs(60),
            max_entries: 2,
        });
        for i in 0..5 {
            let addr: SocketAddr = format!("127.0.0.1:94{:02}", i).parse().unwrap();
            store.record_connected(addr);
        }
        assert_eq!(store.entries.len(), 2);

        let mut reloaded = PeerStore::new(PeerStoreConfig {
            path,
            ttl: Duration::from_secs(60),
            max_entries: 2,
        });
        reloaded.load();
        assert_eq!(reloaded.entries.len(), 2);
    }

    #[test]
    fn load_enforces_max_entries_for_directly_written_store() {
        let path = temp_path("peer_store_load_cap");
        let base_time = SystemTime::now();
        let records = (0..5)
            .map(|i| {
                let addr: SocketAddr = format!("127.0.0.1:95{:02}", i).parse().unwrap();
                PeerRecord {
                    addr,
                    last_updated: base_time + Duration::from_secs(i),
                    last_connected: Some(base_time + Duration::from_secs(i)),
                }
            })
            .collect::<Vec<_>>();
        fs::write(
            &path,
            wire::encode(&records, wire::MAX_PEER_STORE_LEN).expect("encode peer records"),
        )
        .unwrap();

        let mut store = PeerStore::new(PeerStoreConfig {
            path: path.clone(),
            ttl: Duration::from_secs(60),
            max_entries: 2,
        });
        store.load();
        assert_eq!(store.entries.len(), 2);

        let persisted = fs::read(path).unwrap();
        let persisted_records: Vec<PeerRecord> =
            wire::decode(&persisted, wire::MAX_PEER_STORE_LEN).unwrap();
        assert_eq!(persisted_records.len(), 2);
        assert!(store.entries.contains_key(&records[4].addr));
        assert!(store.entries.contains_key(&records[3].addr));
    }

    #[test]
    fn load_removes_legacy_learned_entries_before_capacity_and_rewrites_clean_store() {
        let path = temp_path("peer_store_legacy");
        let config = PeerStoreConfig {
            path: path.clone(),
            ttl: Duration::from_secs(60),
            max_entries: 2,
        };
        let now = SystemTime::now();
        let older = addr_for_peer_id(1);
        let newer = addr_for_peer_id(2);
        let records = vec![
            PeerRecord {
                addr: older,
                last_updated: now,
                last_connected: Some(now - Duration::from_secs(10)),
            },
            PeerRecord {
                addr: newer,
                last_updated: now - Duration::from_secs(5),
                last_connected: Some(now - Duration::from_secs(5)),
            },
            PeerRecord {
                addr: addr_for_peer_id(3),
                last_updated: now,
                last_connected: None,
            },
            PeerRecord {
                addr: older,
                last_updated: now,
                last_connected: None,
            },
        ];
        fs::write(
            &path,
            wire::encode(&records, wire::MAX_PEER_STORE_LEN).unwrap(),
        )
        .unwrap();

        let mut store = PeerStore::new(config.clone());
        store.load();
        assert_eq!(store.addresses(), [newer, older]);
        let cleaned: Vec<PeerRecord> =
            wire::decode(&fs::read(&path).unwrap(), wire::MAX_PEER_STORE_LEN).unwrap();
        assert_eq!(cleaned.len(), 2);
        assert!(cleaned.contains(&records[0]) && cleaned.contains(&records[1]));
        let mut restarted = PeerStore::new(config);
        restarted.load();
        assert_eq!(restarted.addresses(), [newer, older]);
    }
}
