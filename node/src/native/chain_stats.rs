//! Disposable, read-only telemetry. No counter participates in validation.
use super::*;
use poseidon2_v8_state::{Poseidon2V8StateStore, POSEIDON2_V8_DIGEST_BYTES};

const WINDOW: usize = 128;
const DISK_INTERVAL: Duration = Duration::from_secs(60);

#[derive(Clone)]
struct Totals {
    height: u64,
    hash: [u8; 32],
    bytes: u128,
    nullifiers: Option<u64>,
}

#[derive(Clone, Default)]
pub(super) struct Cache {
    recent: VecDeque<Totals>,
    startup_bytes: u128,
    disk: Option<(Instant, Option<u64>)>,
}

impl Cache {
    // Startup already reads the exact stored records, tip first. Retain a
    // bounded suffix so even a fork immediately after startup is inexpensive.
    pub(super) fn observe_reverse(&mut self, block: &NativeBlockMeta, bytes: usize) {
        if self.recent.len() < WINDOW {
            self.recent.push_front(Totals {
                height: block.height,
                hash: block.hash,
                bytes: self.startup_bytes,
                nullifiers: None,
            });
        }
        self.startup_bytes += bytes as u128;
    }

    pub(super) fn finish_reverse(mut self) -> Self {
        for entry in &mut self.recent {
            entry.bytes = self.startup_bytes - entry.bytes;
        }
        self.startup_bytes = 0;
        self
    }

    fn refresh(
        &mut self,
        height: u64,
        mut hash_at: impl FnMut(u64) -> Result<[u8; 32]>,
        mut record_bytes: impl FnMut([u8; 32]) -> Result<u64>,
        mut introduced: impl FnMut([u8; 32]) -> Result<u64>,
        recount: impl FnOnce() -> Result<u64>,
    ) -> Result<&Totals> {
        while let Some(prev) = self.recent.back() {
            if prev.height <= height && hash_at(prev.height)? == prev.hash {
                break;
            }
            self.recent.pop_back();
        }

        // A deeper fork rebuilds from genesis, outside the publication lock.
        while self.recent.back().is_none_or(|p| p.height < height) {
            let next = self.recent.back().map_or(0, |p| p.height + 1);
            let hash = hash_at(next)?;
            let prev = self.recent.back();
            let bytes = prev.map_or(0, |p| p.bytes) + u128::from(record_bytes(hash)?);
            let nullifiers = match prev.and_then(|p| p.nullifiers) {
                Some(n) => Some(
                    n.checked_add(introduced(hash)?)
                        .context("nullifier count overflow")?,
                ),
                None => None,
            };
            if self.recent.len() == WINDOW {
                self.recent.pop_front();
            }
            self.recent.push_back(Totals {
                height: next,
                hash,
                bytes,
                nullifiers,
            });
        }
        let tip = self.recent.back_mut().context("missing stats tip")?;
        if tip.nullifiers.is_none() {
            tip.nullifiers = Some(recount()?);
        }
        Ok(tip)
    }
}

impl NativeNode {
    fn stats_tip(&self) -> Result<(u64, [u8; 32], u64)> {
        let _publication = self.block_publication.read();
        self.ensure_native_storage_healthy()?;
        let state = self.state.read();
        Ok((
            state.best.height,
            state.best.hash,
            self.canonical_state_generation.load(Ordering::Acquire),
        ))
    }

    pub(super) fn chain_stats(&self) -> Result<Value> {
        let mut saved = self
            .chain_stats
            .try_lock()
            .context("chain stats busy, retry")?;
        let anchor = self.stats_tip()?;
        let (height, hash, _) = anchor;
        let store = Poseidon2V8StateStore::stats_reader(&self.poseidon2_v8_tree);
        let tip = store.tip().context("V8 statistics unavailable")?;
        anyhow::ensure!(
            (tip.height(), tip.block_hash()) == (height, hash),
            "V8 tip mismatch"
        );
        let leaves = store.note_tip()?.leaf_count();

        // Stage updates privately. A concurrent reorg (including an ABA) or
        // failed read must leave the last consistent counters untouched.
        let mut sample = saved.clone();
        let totals = sample.refresh(
            height,
            |h| self.hash_by_height(h)?.context("missing canonical height"),
            |id| {
                Ok(self
                    .block_tree
                    .get(id)?
                    .context("missing canonical block")?
                    .len() as u64)
            },
            |id| store.introduced_count(id),
            || store.canonical_nullifier_count(),
        )?;
        anyhow::ensure!(totals.hash == hash, "canonical stats tip mismatch");
        let chain_bytes = u64::try_from(totals.bytes)?;
        let nullifiers = totals.nullifiers.context("missing nullifier count")?;
        let shielded_bytes = leaves
            .checked_add(nullifiers)
            .and_then(|n| n.checked_mul(POSEIDON2_V8_DIGEST_BYTES as u64))
            .context("shielded size overflow")?;

        // Sled traverses blob metadata. Cache failures too, and never return
        // filesystem details. This local estimate has no consensus meaning.
        if sample
            .disk
            .is_none_or(|(at, _)| at.elapsed() >= DISK_INTERVAL)
        {
            sample.disk = Some((Instant::now(), self.db.size_on_disk().ok()));
        }
        anyhow::ensure!(self.stats_tip()? == anchor, "canonical tip changed, retry");
        *saved = sample;
        Ok(json!({
            "height": height, "hash": hex32(&hash),
            "note_leaves": leaves, "nullifiers": nullifiers,
            "shielded_set_bytes": shielded_bytes, "canonical_block_bytes": chain_bytes,
            "database_bytes": saved.disk.and_then(|(_, size)| size),
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chain_stats_reuses_ancestors_and_replaces_orphaned_suffixes() -> Result<()> {
        let mut cache = Cache::default();
        let mut reads = vec![];
        let mut sample = |path: &[u8], baseline: Option<u64>| -> Result<_> {
            let tip = cache.refresh(
                path.len() as u64 - 1,
                |h| Ok([path[h as usize]; 32]),
                |id| {
                    reads.push(id[0]);
                    Ok(u64::from(id[0]) * 10)
                },
                |id| Ok(u64::from(id[0])),
                || baseline.context("unexpected full nullifier scan"),
            )?;
            Ok((tip.bytes, tip.nullifiers.unwrap()))
        };
        assert_eq!(sample(&[1], Some(0))?, (10, 0));
        assert_eq!(sample(&[1, 2, 3], None)?, (60, 5));
        assert_eq!(sample(&[1, 2, 3], None)?, (60, 5));
        assert_eq!(sample(&[1, 2, 4], None)?, (70, 6));
        assert_eq!(sample(&[1], None)?, (10, 0));
        assert_eq!(sample(&[9, 8], Some(2))?, (170, 2));
        assert_eq!(reads, [1, 2, 3, 4, 9, 8]);
        Ok(())
    }
}
