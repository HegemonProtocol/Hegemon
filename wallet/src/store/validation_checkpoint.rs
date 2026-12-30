//! Local, disposable evidence that this precise encrypted image came from
//! full validation or from extending validated history with checked pages.
//! No keys, timestamps or validation flags are added to the wallet format.
use super::*;
use blake2::{digest::Mac, Blake2bMac512};
use sha2::{Digest, Sha512};
use zeroize::Zeroizing;

// Change this domain whenever the validation or incremental append rules change.
const DOMAIN: &[u8] = b"hegemon/wallet/v8/history-validated/v1\0";

#[derive(Debug, Default)]
pub(super) struct Checkpoint {
    directory: Option<PathBuf>,
    // Always accessed under the wallet state lock, except during construction.
    // None also prevents an unrelated write from certifying an unknown prefix.
    image: Mutex<Option<[u8; 64]>>,
}

pub(super) fn configured_directory() -> Option<PathBuf> {
    if !cfg!(unix) || cfg!(test) {
        return None;
    }
    match std::env::var_os("HEGEMON_WALLET_CACHE_DIR") {
        Some(path) => Some(PathBuf::from(path)).filter(|p| p.is_absolute()),
        None => Some(std::env::home_dir()?.join(".hegemon-wallet-validation")),
    }
}

impl Checkpoint {
    pub(super) fn new(directory: Option<PathBuf>) -> Self {
        Self {
            directory,
            ..Self::default()
        }
    }

    pub(super) fn invalidate(&self) {
        if let Ok(mut image) = self.image.lock() {
            *image = None;
        }
    }

    // Hash the exact bytes just authenticated or successfully published.
    // Never certify a later re-read of a path that may have been replaced.
    pub(super) fn remember(&self, bytes: &[u8], validated: bool) {
        if self.directory.is_some() {
            if let Ok(mut image) = self.image.lock() {
                *image = validated.then(|| Sha512::digest(bytes).into());
            }
        }
    }

    fn mac(
        &self,
        path: &Path,
        wallet_key: &[u8; KEY_LEN],
        state: &WalletState,
        create: bool,
    ) -> Option<(PathBuf, Blake2bMac512)> {
        let image = (*self.image.lock().ok()?)?;
        let context = state
            .native_launch_context
            .as_ref()?
            .current_context()
            .ok()?;
        context.require_source_authority().ok()?;
        let tip = state.poseidon2_v8.tip().ok()?;
        if state.poseidon2_v8.canonical_hash(0)? != context.genesis_hash()
            || state.private_spend_relation_digest.is_none()
        {
            return None;
        }
        let directory = self.directory.as_deref()?;
        let device = local_key(directory, path, create)?;
        let slot = Sha512::digest(path.as_os_str().as_encoded_bytes());
        let record = directory.join(format!("{}.tag", hex::encode(slot)));
        let mut mac = <Blake2bMac512 as Mac>::new_from_slice(&*device).ok()?;
        mac.update(DOMAIN);
        mac.update(crate::RELEASE_VERSION.as_bytes());
        mac.update(&slot);
        mac.update(wallet_key);
        mac.update(&image);
        mac.update(&context.chain_id());
        mac.update(&context.genesis_hash());
        mac.update(&context.manifest_digest());
        mac.update(&tip.height.to_le_bytes());
        mac.update(&tip.block_hash);
        Some((record, mac))
    }

    pub(super) fn matches(&self, path: &Path, key: &[u8; KEY_LEN], state: &WalletState) -> bool {
        let Some((record, mac)) = self.mac(path, key, state, false) else {
            return false;
        };
        private_bytes::<64>(&record).is_some_and(|tag| mac.verify_slice(&*tag).is_ok())
    }

    fn save(&self, path: &Path, key: &[u8; KEY_LEN], state: &WalletState) {
        let Some((record, mac)) = self.mac(path, key, state, true) else {
            return;
        };
        if let Some(tag) = private_bytes::<64>(&record) {
            if mac.clone().verify_slice(&*tag).is_ok() {
                return;
            }
        } else if fs::symlink_metadata(&record).is_ok() {
            // Leave unexpected files and links alone.
            return;
        }
        let _ = publish_private_file(&record, &mac.finalize().into_bytes(), true);
    }
}

impl WalletStore {
    /// Best-effort optimization after the caller checks the synced block
    /// against its live source. This never grants authority to skip sync.
    pub fn checkpoint_private_spend_sync(
        &self,
        token: &crate::private_spend_rpc::SourcePrivateSpendAuthority,
        height: u64,
        hash: [u8; 32],
    ) {
        if self.read_only || self.staging_birth || self.checkpoint.directory.is_none() {
            return;
        }
        let Ok(state) = self.state.lock() else { return };
        if !self.mirror_validated.load(Ordering::Relaxed)
            || self.unpublished_changes.load(Ordering::Relaxed)
            || !state
                .native_launch_context
                .as_ref()
                .is_some_and(|c| c.require_match(token.context()).is_ok())
            || !state
                .poseidon2_v8
                .tip()
                .is_ok_and(|t| t.height == height && t.block_hash == hash)
        {
            return;
        }
        self.checkpoint.save(&self.path, &self.key, &state);
    }
}

#[cfg(unix)]
fn local_key(directory: &Path, wallet: &Path, create: bool) -> Option<Zeroizing<[u8; 32]>> {
    use std::os::unix::fs::{DirBuilderExt, MetadataExt};
    if !directory.is_absolute() || wallet.starts_with(directory) {
        return None;
    }
    let owner = fs::metadata(std::env::home_dir()?).ok()?.uid();
    if create && !directory.exists() {
        let _ = fs::DirBuilder::new().mode(0o700).create(directory);
    }
    let meta = fs::symlink_metadata(directory).ok()?;
    if !meta.is_dir()
        || meta.uid() != owner
        || meta.mode() & 0o077 != 0
        || fs::canonicalize(directory).ok()? != directory
    {
        return None;
    }
    let path = directory.join("validation.key");
    if create && fs::symlink_metadata(&path).is_err() {
        let mut key = Zeroizing::new([0; 32]);
        OsRng.try_fill_bytes(&mut *key).ok()?;
        // Atomic no-clobber install. A concurrent winner supplies the key.
        let _ = publish_private_file(&path, &*key, false);
    }
    private_bytes(&path)
}

#[cfg(unix)]
fn private_bytes<const N: usize>(path: &Path) -> Option<Zeroizing<[u8; N]>> {
    use std::io::Read;
    use std::os::unix::fs::MetadataExt;
    let meta = fs::symlink_metadata(path).ok()?;
    if !meta.is_file()
        || meta.len() != N as u64
        || meta.mode() & 0o077 != 0
        || meta.nlink() != 1
        || meta.uid() != fs::metadata(path.parent()?).ok()?.uid()
    {
        return None;
    }
    let mut file = fs::File::open(path).ok()?;
    let opened = file.metadata().ok()?;
    if opened.dev() != meta.dev() || opened.ino() != meta.ino() {
        return None;
    }
    let mut bytes = Zeroizing::new([0u8; N]);
    file.read_exact(&mut *bytes).ok()?;
    (file.read(&mut [0]).ok()? == 0).then_some(bytes)
}

#[cfg(not(unix))]
fn local_key(_: &Path, _: &Path, _: bool) -> Option<Zeroizing<[u8; 32]>> {
    None
}

#[cfg(not(unix))]
fn private_bytes<const N: usize>(_: &Path) -> Option<Zeroizing<[u8; N]>> {
    None
}

#[cfg(all(test, unix, feature = "rpc-client"))]
mod tests {
    use super::*;
    use crate::private_spend_rpc::SourcePrivateSpendAuthority;
    use std::os::unix::fs::{symlink, PermissionsExt};

    fn authority() -> SourcePrivateSpendAuthority {
        let (config, parameters, genesis, _) = crate::async_sync::tests::release_rpc_fixture();
        let manifest = serde_json::to_vec(&config["networkManifest"]).unwrap();
        SourcePrivateSpendAuthority::from_verified_node(
            &manifest,
            genesis,
            genesis,
            &config,
            &parameters,
            1,
        )
        .unwrap()
    }

    fn create(base: &Path, source: &SourcePrivateSpendAuthority) -> WalletStore {
        let base = base.canonicalize().unwrap();
        let mut store = WalletStore::create_full(base.join("wallet"), "test").unwrap();
        store.checkpoint = Checkpoint::new(Some(base.join("cache")));
        store
            .initialize_private_spend_source_context(source)
            .unwrap();
        store
    }

    fn append(store: &WalletStore, source: &SourcePrivateSpendAuthority, hash: [u8; 32]) {
        let parent = store.poseidon2_v8_tip().unwrap();
        let block = Poseidon2V8CanonicalBlock {
            height: parent.height + 1,
            parent_hash: parent.block_hash,
            hash,
            action_bytes: vec![],
        };
        store
            .apply_private_spend_source_page(&[block], source)
            .unwrap();
    }

    fn matches(store: &WalletStore) -> bool {
        let state = store.state.lock().unwrap();
        store.checkpoint.matches(&store.path, &store.key, &state)
    }

    fn save(store: &WalletStore, source: &SourcePrivateSpendAuthority) {
        let tip = store.poseidon2_v8_tip().unwrap();
        store.checkpoint_private_spend_sync(source, tip.height, tip.block_hash);
    }

    #[test]
    fn private_spend_replay_tags_only_the_finished_image_and_skips_noop_writes() {
        let dir = tempfile::tempdir().unwrap();
        let source = authority();
        let store = create(dir.path(), &source);
        save(&store, &source);
        assert!(matches(&store));
        let path = store.path.clone();
        let original = fs::read(&path).unwrap();
        let mut replay = store.start_private_spend_replay(1).unwrap();
        let block = Poseidon2V8CanonicalBlock {
            height: 1,
            parent_hash: replay.tip().unwrap().block_hash,
            hash: [11; 32],
            action_bytes: vec![],
        };
        replay.apply_source_page(&[block], &source).unwrap();
        assert!(fs::read(&path).unwrap() == original);
        let store = replay.finish([11; 32]).unwrap();
        assert!(!matches(&store));
        save(&store, &source);
        assert!(matches(&store));
        let saved = fs::read(&path).unwrap();
        let store = store
            .start_private_spend_replay(1)
            .unwrap()
            .finish([11; 32])
            .unwrap();
        assert!(matches(&store));
        assert!(fs::read(path).unwrap() == saved);
    }

    #[test]
    fn checkpoint_binds_exact_wallet_path_key_tip_and_published_image() {
        let dir = tempfile::tempdir().unwrap();
        let source = authority();
        let store = create(dir.path(), &source);
        append(&store, &source, [11; 32]);
        let path = store.path.clone();
        let cache = store.checkpoint.directory.clone();
        let bytes = fs::read(&path).unwrap();
        assert!(!matches(&store));
        store.checkpoint_private_spend_sync(&source, 1, [12; 32]);
        assert!(!matches(&store));
        save(&store, &source);
        assert!(matches(&store));
        assert!(bytes == fs::read(&path).unwrap());
        {
            let state = store.state.lock().unwrap();
            assert!(!store.checkpoint.matches(&path, &[1; 32], &state));
            let other = path.with_extension("copy");
            let (a, _) = store
                .checkpoint
                .mac(&path, &store.key, &state, false)
                .unwrap();
            let (b, _) = store
                .checkpoint
                .mac(&other, &store.key, &state, false)
                .unwrap();
            fs::copy(&a, &b).unwrap();
            assert!(!store.checkpoint.matches(&other, &store.key, &state));
        }
        drop(store);
        let open = || WalletStore::open_inner(&path, "test", false, cache.clone()).unwrap();
        assert!(WalletStore::open_inner(&path, "wrong", false, cache.clone()).is_err());
        assert!(!matches(
            &WalletStore::open_inner(&path, "test", true, cache.clone()).unwrap()
        ));
        let store = open();
        assert!(matches(&store));
        // Re-encryption changes the image even at exactly the same tip.
        store.write_locked().unwrap();
        assert!(!matches(&store));
        save(&store, &source);
        assert!(matches(&store));
        append(&store, &source, [12; 32]);
        assert!(!matches(&store));
        save(&store, &source);
        assert!(matches(&store));
        drop(store);
        let store = open();
        assert!(matches(&store));
        assert_eq!(store.poseidon2_v8_tip().unwrap().height, 2);
        store.rollback_poseidon2_v8_to(1, [11; 32]).unwrap();
        assert!(!matches(&store));
        append(&store, &source, [13; 32]);
        assert!(!matches(&store));
        save(&store, &source);
        drop(store);
        let fork = open();
        assert!(matches(&fork));
        assert_eq!(fork.poseidon2_v8_tip().unwrap().block_hash, [13; 32]);
        fork.reset_sync_state().unwrap();
        assert!(!matches(&fork));
    }

    #[test]
    fn checkpoint_corruption_and_unavailable_storage_fall_back_to_full_verification() {
        let dir = tempfile::tempdir().unwrap();
        let source = authority();
        let store = create(dir.path(), &source);
        append(&store, &source, [11; 32]);
        save(&store, &source);
        let path = store.path.clone();
        let cache = store.checkpoint.directory.clone().unwrap();
        let key = cache.join("validation.key");
        let tag = store
            .checkpoint
            .mac(&path, &store.key, &store.state.lock().unwrap(), false)
            .unwrap()
            .0;
        assert_eq!(fs::metadata(&key).unwrap().permissions().mode() & 0o077, 0);
        assert_eq!(fs::metadata(&tag).unwrap().len(), 64);
        let bytes = fs::read(&path).unwrap();
        drop(store);
        let open = || WalletStore::open_inner(&path, "test", false, Some(cache.clone())).unwrap();
        fs::write(&tag, [0u8; 64]).unwrap();
        let store = open();
        assert!(!matches(&store));
        save(&store, &source);
        assert!(matches(&store));
        fs::write(&key, [2u8; 32]).unwrap();
        assert!(!matches(&store));
        save(&store, &source);
        assert!(matches(&store));
        fs::set_permissions(&cache, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(!matches(&store));
        fs::set_permissions(&cache, fs::Permissions::from_mode(0o700)).unwrap();
        assert!(matches(&store));
        fs::rename(&tag, cache.join("moved")).unwrap();
        symlink(cache.join("moved"), &tag).unwrap();
        assert!(!matches(&store));
        save(&store, &source);
        assert!(tag.is_symlink());
        drop(store);
        let store = open();
        assert!(!matches(&store));
        assert!(fs::read(&path).unwrap() == bytes);
        drop(store);
        let mut damaged = bytes;
        *damaged.last_mut().unwrap() ^= 1;
        fs::write(&path, damaged).unwrap();
        assert!(WalletStore::open_inner(&path, "test", false, Some(cache)).is_err());
    }

    #[test]
    fn failed_page_never_issues_a_checkpoint() {
        let dir = tempfile::tempdir().unwrap();
        let source = authority();
        let mut store = create(dir.path(), &source);
        append(&store, &source, [11; 32]);
        let path = store.path.clone();
        let snapshot = fs::read(&path).unwrap();
        store.path = path.join("invalid");
        let next = Poseidon2V8CanonicalBlock {
            height: 2,
            hash: [12; 32],
            parent_hash: [11; 32],
            action_bytes: vec![],
        };
        assert!(store
            .apply_private_spend_source_page(&[next], &source)
            .is_err());
        store.path = path.clone();
        save(&store, &source);
        assert!(!matches(&store));
        assert!(!store.checkpoint.directory.as_ref().unwrap().exists());
        assert!(snapshot == fs::read(&path).unwrap());
        assert_eq!(store.poseidon2_v8_tip().unwrap().height, 1);
    }
}
