//! Optional, node-local evidence for the exact chain we have already verified.
//! No peer, chain checkpoint, file timestamp or database marker is authoritative.
//! The key is outside the database. Cache errors only cost a full verification.
use super::*;
use crypto::hashes::{local_validation_tag, verify_local_validation_tag, LocalValidationKey};
use poseidon2_v8_state::Poseidon2V8CanonicalPlan;
use sha2::{Digest, Sha512};

const TAG: &[u8] = b"native.restart.v1";
const DOMAIN: &[u8] = b"hegemon/native/verified-restart/v1\0";
const MAX_ROWS: usize = 2_000_000;
type Fingerprint = [u8; 48];

pub(super) struct Cache {
    key: LocalValidationKey,
    context: [u8; 64],
    force: bool,
    verified: Mutex<Option<Verified>>,
}

// Store only ordered digests. The startup snapshot has already checked the
// exact canonical height-to-hash mapping and every block's body encoding.
struct Verified {
    history: Sha512,
    count: u64,
    recent: VecDeque<Fingerprint>,
    updates: sled::Batch,
    rows: TypedRows,
    tip: [u8; 32],
    pending: bool,
}

// Only buckets touched by an append need to be hashed again. Their order,
// row order, counts and all key/value boundaries are fixed in the image.
#[derive(Default)]
struct Bucket {
    entries: BTreeMap<Vec<u8>, Fingerprint>,
    digest: Option<[u8; 64]>,
}

struct TypedRows {
    buckets: Vec<Bucket>,
    count: usize,
}

impl TypedRows {
    fn new() -> Self {
        Self {
            buckets: (0..1024).map(|_| Bucket::default()).collect(),
            count: 0,
        }
    }

    fn insert(&mut self, key: &[u8], value: &[u8]) {
        let hash = crypto::hashes::blake2b_384(key);
        let slot = u16::from_le_bytes([hash[0], hash[1]]) as usize % self.buckets.len();
        let bucket = &mut self.buckets[slot];
        bucket.digest = None;
        if bucket
            .entries
            .insert(key.to_vec(), row(key, value))
            .is_none()
        {
            self.count += 1;
        }
    }

    fn bind(&mut self, image: &mut Sha512) {
        image.update((self.count as u64).to_le_bytes());
        image.update((self.buckets.len() as u64).to_le_bytes());
        for bucket in &mut self.buckets {
            let digest = bucket.digest.get_or_insert_with(|| {
                let mut ordered = Sha512::new();
                ordered.update((bucket.entries.len() as u64).to_le_bytes());
                for digest in bucket.entries.values() {
                    ordered.update(digest);
                }
                ordered.finalize().into()
            });
            image.update(digest);
        }
    }
}

fn row(key: &[u8], value: &[u8]) -> Fingerprint {
    crypto::hashes::blake2b_384_domain_hash(
        b"hegemon.native.restart.typed.row.v1",
        [
            &(key.len() as u64).to_le_bytes()[..],
            key,
            &(value.len() as u64).to_le_bytes()[..],
            value,
        ],
    )
}

fn parent_key(height: u64) -> Vec<u8> {
    let slot = height % MAX_NATIVE_IN_PROCESS_CANONICAL_CHECKPOINTS as u64;
    [b"native.restart.parent.v1/".as_slice(), &slot.to_be_bytes()].concat()
}

impl Verified {
    fn snapshot(chain: &ValidatedCanonicalChainSnapshot, tree: &sled::Tree) -> Result<Self> {
        let mut rows = TypedRows::new();
        for pair in tree.iter() {
            let (key, value) = pair?;
            anyhow::ensure!(
                key.len() <= 128 && rows.count < MAX_ROWS,
                "restart index budget"
            );
            rows.insert(&key, &value);
        }
        let best = chain.blocks().last().context("empty restart snapshot")?;
        Ok(Self {
            rows,
            history: Sha512::new().chain_update(chain.record_digests().as_flattened()),
            count: chain.record_digests().len() as u64,
            recent: VecDeque::new(),
            updates: sled::Batch::default(),
            tip: best.hash,
            pending: false,
        })
    }

    fn digest(&mut self, node: &NativeNode, cache: &Cache) -> Result<[u8; 64]> {
        let state = node.state.read();
        let best = &state.best;
        anyhow::ensure!(
            best.hash == self.tip && best.height.checked_add(1) == Some(self.count),
            "restart tip mismatch"
        );
        // Recreate the semantic checkpoint from the active state. Never sign
        // the checkpoint bytes fetched from the database.
        let tip = node_impl::native_canonical_state_checkpoint(
            best,
            &state.commitment_tree,
            &state.nullifier_accumulator,
            &state.header_mmr_peaks,
        )?
        .encode();
        let mut mac = Sha512::new();
        mac.update(DOMAIN);
        mac.update(&cache.context);
        mac.update(&best.chain_id);
        mac.update(&best.rules_hash);
        mac.update(&best.supply_digest.to_le_bytes());
        mac.update(&(tip.len() as u64).to_le_bytes());
        mac.update(&tip);
        drop(state);
        mac.update(self.count.to_le_bytes());
        mac.update(self.history.clone().finalize());
        anyhow::ensure!(
            self.recent.len() as u64
                == (self.count - 1).min(MAX_NATIVE_IN_PROCESS_CANONICAL_CHECKPOINTS as u64),
            "incomplete restart parent window"
        );
        mac.update((self.recent.len() as u64).to_le_bytes());
        for digest in &self.recent {
            mac.update(digest);
        }
        self.rows.bind(&mut mac);
        Ok(mac.finalize().into())
    }

    // Retain just the last 512 verified parents. Dedicated circular slots
    // avoid relying on the presence or provenance of diagnostic checkpoints.
    fn add_parent(&mut self, height: u64, encoded: Vec<u8>) {
        let key = parent_key(height);
        if self.recent.len() == MAX_NATIVE_IN_PROCESS_CANONICAL_CHECKPOINTS {
            self.recent.pop_front();
        }
        self.recent.push_back(row(&key, &encoded));
        self.updates.insert(key, encoded);
    }

    // Only extend the already validated image with a verified transaction
    // plan. Never re-read and certify arbitrary historical rows during import.
    fn extend<'a>(
        &mut self,
        plan: &Poseidon2V8CanonicalPlan,
        blocks: impl Iterator<Item = &'a NativeBlockMeta>,
        parents: &[NativeCanonicalCheckpointRows],
    ) -> Result<()> {
        let parent = plan.attach_parent();
        anyhow::ensure!(
            !self.pending
                && parent.block_hash() == self.tip
                && parent.height().checked_add(1) == Some(self.count),
            "restart parent mismatch"
        );
        let mut remaining = parents.iter();
        for meta in blocks {
            anyhow::ensure!(
                meta.parent_hash == self.tip && meta.height == self.count,
                "restart block linkage"
            );
            let (_, bytes, _, _) = remaining.next().context("missing restart parent")?;
            let parent: NativeCanonicalStateCheckpointV1 =
                decode_scale_exact(bytes, "restart parent")?;
            node_impl::validate_native_canonical_state_checkpoint(&parent, meta)?;
            self.add_parent(meta.height, bytes.clone());
            self.history
                .update(native_startup_record_digest(&bincode::serialize(meta)?));
            self.count += 1;
            self.tip = meta.hash;
        }
        anyhow::ensure!(
            remaining.next().is_none()
                && self.tip == plan.final_tip().block_hash()
                && plan.final_tip().height().checked_add(1) == Some(self.count),
            "restart plan tip"
        );
        anyhow::ensure!(
            plan.visit_restart_append(|key, value| {
                self.rows.insert(key, value);
            }) && self.rows.count <= MAX_ROWS,
            "restart requires verified append"
        );
        self.pending = true;
        Ok(())
    }
}

impl Cache {
    pub(super) fn configure(
        config: &NativeConfig,
        directory: Option<PathBuf>,
        force: bool,
    ) -> Option<Self> {
        let directory = directory?;
        match Self::open(config, &directory, force) {
            Ok(cache) => Some(cache),
            Err(error) => {
                warn!(%error, "local restart cache unavailable; verifying history from genesis");
                None
            }
        }
    }

    fn open(config: &NativeConfig, directory: &Path, force: bool) -> Result<Self> {
        let db = fs::canonicalize(&config.db_path)?;
        let base = fs::canonicalize(&config.base_path)?;
        anyhow::ensure!(
            directory.is_absolute()
                && !directory.starts_with(&base)
                && !directory.starts_with(&db)
                && !db.starts_with(directory),
            "use an absolute private restart key directory outside node storage"
        );
        let manifest = match config.network.manifest_digest() {
            Some(value) if config.network.profile() == NativeNetworkProfile::Mainnet => value,
            // The disposable solo-payout lifecycle exercises genuine spends
            // with a development manifest. Never enable this in a node binary.
            #[cfg(all(test, unix, feature = "solo-payout-rehearsal"))]
            Some(value)
                if config.dev
                    && config.network.profile() == NativeNetworkProfile::Development
                    && config
                        .network
                        .development_candidate()
                        .is_some_and(|candidate| {
                            candidate.private_spend_only
                                && candidate.assets.is_none()
                                && candidate.recovery.is_none()
                        }) =>
            {
                value
            }
            #[cfg(test)]
            None => [0; 64],
            _ => anyhow::bail!("authenticated restart requires a mainnet manifest"),
        };
        let mut identity = Sha512::new();
        identity.update(DOMAIN);
        identity.update(manifest);
        identity.update(config.pow_bits.to_le_bytes());
        let path = db.as_os_str().as_encoded_bytes();
        identity.update((path.len() as u64).to_le_bytes());
        identity.update(path);
        // A verifier or rules upgrade must earn its own validation. On Linux
        // open the actual running executable even if its path was replaced.
        #[cfg(target_os = "linux")]
        let executable = PathBuf::from("/proc/self/exe");
        #[cfg(not(target_os = "linux"))]
        let executable = std::env::current_exe()?;
        std::io::copy(&mut fs::File::open(executable)?, &mut identity)?;
        Ok(Self {
            key: local_key(directory)?,
            context: identity.finalize().into(),
            force,
            verified: Mutex::new(None),
        })
    }

    fn eligible(node: &NativeNode, chain: &ValidatedCanonicalChainSnapshot) -> bool {
        let Some(genesis) = chain.blocks().first() else {
            return false;
        };
        node.native_proof_binding_for_replay().is_ok_and(|source| {
            source.is_some_and(|source| source.activation_genesis_hash() == genesis.hash)
        })
    }

    pub(super) fn resume(
        &self,
        node: &NativeNode,
        chain: &ValidatedCanonicalChainSnapshot,
    ) -> Option<Vec<NativeCanonicalStateCheckpointV1>> {
        if self.force || !Self::eligible(node, chain) {
            return None;
        }
        let tag = node.meta_tree.get(TAG).ok()??;
        if tag.len() != 64 {
            return None;
        }
        let mut image = Verified::snapshot(chain, &node.poseidon2_v8_tree).ok()?;
        let first = chain
            .blocks()
            .len()
            .saturating_sub(MAX_NATIVE_IN_PROCESS_CANONICAL_CHECKPOINTS)
            .max(1);
        let mut parents = Vec::new();
        for index in first..chain.blocks().len() {
            let key = parent_key(index as u64);
            let bytes = node.meta_tree.get(&key).ok()??;
            if bytes.len() > 64 * 1024 {
                return None;
            }
            image.recent.push_back(row(&key, &bytes));
            parents.push((index, bytes));
        }
        if !verify_local_validation_tag(&self.key, &image.digest(node, self).ok()?, &tag) {
            return None;
        }

        // Decode only after authentication. A missing parent forces the same
        // full reconstruction that originally populated the fork cache.
        let mut recent = Vec::with_capacity(parents.len());
        for (index, encoded) in parents {
            let checkpoint = decode_scale_exact(&encoded, "authenticated restart parent").ok()?;
            node_impl::validate_native_canonical_state_checkpoint(
                &checkpoint,
                &chain.load(index).ok()?,
            )
            .ok()?;
            recent.push(checkpoint);
        }
        *self.verified.lock() = Some(image);
        Some(recent)
    }

    // Only called after full proof replay and exact typed row equality.
    // Take the independent scratch rows, not the database being checked.
    pub(super) fn remember(
        &self,
        node: &NativeNode,
        chain: &ValidatedCanonicalChainSnapshot,
        scratch: &sled::Db,
        recent: &[NativeCanonicalStateCheckpointV1],
    ) {
        if Self::eligible(node, chain) {
            let result = scratch
                .open_tree(poseidon2_v8_state::POSEIDON2_V8_STATE_TREE_NAME)
                .map_err(anyhow::Error::from)
                .and_then(|tree| Verified::snapshot(chain, &tree));
            match result {
                Ok(mut image) => {
                    for checkpoint in recent {
                        image.add_parent(checkpoint.height, checkpoint.encode());
                    }
                    image.pending = true;
                    *self.verified.lock() = Some(image);
                }
                Err(error) => warn!(%error, "could not retain verified restart snapshot"),
            }
        }
    }

    pub(super) fn stage<'a>(
        &self,
        plan: &Poseidon2V8CanonicalPlan,
        blocks: impl Iterator<Item = &'a NativeBlockMeta>,
        parents: &[NativeCanonicalCheckpointRows],
    ) {
        let mut state = self.verified.lock();
        if let Some(image) = state.as_mut() {
            if let Err(error) = image.extend(plan, blocks, parents) {
                warn!(%error, "restart cache invalidated; next open will verify from genesis");
                *state = None;
            }
        }
    }

    pub(super) fn publish(&self, node: &NativeNode) {
        let mut state = self.verified.lock();
        let Some(image) = state.as_mut() else { return };
        if !image.pending {
            return;
        }
        let result = (|| -> Result<()> {
            node.ensure_native_storage_healthy()?;
            let tag = local_validation_tag(&self.key, &image.digest(node, self)?);
            // Replace tag and changed parent slots together after the durability barrier.
            // A crash between commits leaves an old tag that cannot authenticate
            // a different tip. A stale or absent tag always means full replay.
            let mut updates = std::mem::take(&mut image.updates);
            updates.insert(TAG, &tag[..]);
            node.meta_tree.apply_batch(updates)?;
            node.meta_tree.flush()?;
            Ok(())
        })();
        if let Err(error) = result {
            warn!(%error, "restart cache write failed; next open will verify from genesis");
            *state = None;
        } else {
            image.pending = false;
            debug!(
                height = image.count - 1,
                "authenticated restart checkpoint saved"
            );
        }
    }
}

#[cfg(unix)]
fn local_key(directory: &Path) -> Result<LocalValidationKey> {
    use rand::RngCore;
    use std::io::{Read, Write};
    use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
    if !directory.try_exists()? {
        fs::DirBuilder::new().mode(0o700).create(directory)?;
    }
    let metadata = fs::symlink_metadata(directory)?;
    anyhow::ensure!(
        metadata.is_dir()
            && metadata.mode() & 0o077 == 0
            && fs::canonicalize(directory)? == directory,
        "restart key directory must be canonical, private and link-free"
    );
    let owner = fs::metadata(std::env::home_dir().context("no account home")?)?.uid();
    anyhow::ensure!(metadata.uid() == owner, "wrong restart key directory owner");
    let file = directory.join("validation.key");
    let mut bytes = LocalValidationKey::new([0u8; 64]);
    // A concurrent creator may win. Never replace an existing private key.
    if let Err(error) = fs::symlink_metadata(&file) {
        if error.kind() != std::io::ErrorKind::NotFound {
            return Err(error.into());
        }
        let mut rng = rand::rngs::OsRng;
        rng.try_fill_bytes(&mut *bytes)?;
        let tmp = directory.join(format!(".restart-{:016x}", rng.next_u64()));
        let mut out = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp)?;
        let created = (|| -> Result<()> {
            out.write_all(&*bytes)?;
            out.sync_all()?;
            match fs::hard_link(&tmp, &file) {
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => (),
                other => other?,
            }
            Ok(())
        })();
        fs::remove_file(&tmp)?;
        created?;
        fs::File::open(directory)?.sync_all()?;
    }
    let before = fs::symlink_metadata(&file)?;
    anyhow::ensure!(
        before.is_file()
            && before.len() == 64
            && before.uid() == owner
            && before.nlink() == 1
            && before.mode() & 0o077 == 0,
        "expected private 64-byte restart key"
    );
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(target_os = "linux")]
    options.custom_flags(0x20000 | 0x800); // O_NOFOLLOW | O_NONBLOCK
    #[cfg(target_os = "macos")]
    options.custom_flags(0x100 | 0x4);
    let mut reader = options.open(file)?;
    let after = reader.metadata()?;
    anyhow::ensure!(
        after.ino() == before.ino()
            && after.dev() == before.dev()
            && after.mode() == before.mode()
            && after.nlink() == 1
            && after.uid() == owner,
        "restart key changed during open"
    );
    reader.read_exact(&mut *bytes)?;
    anyhow::ensure!(reader.read(&mut [0])? == 0, "restart key length changed");
    Ok(bytes)
}

#[cfg(not(unix))]
fn local_key(_: &Path) -> Result<LocalValidationKey> {
    anyhow::bail!("private restart key permissions unsupported on this platform")
}
