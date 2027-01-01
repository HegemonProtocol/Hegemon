//! Exercise restart through normal canonical publication and real on-disk
//! databases. The production verifier identity is replaced only by the
//! thread-local V8 test fixture used by the full-replay tests.
#![cfg(unix)]

use super::*;
use std::os::unix::fs::PermissionsExt;

const BITS: u32 = 0x207f_ffff;
const TAG: &[u8] = b"native.restart.v1";

struct Fixture {
    _root: tempfile::TempDir,
    _binding: poseidon2_v8_verifier::Poseidon2V8TestBindingGuard,
    config: NativeConfig,
    keys: PathBuf,
}

impl Fixture {
    fn new() -> Result<Self> {
        let root = tempfile::tempdir()?;
        let path = root.path().canonicalize()?;
        let production = test_poseidon2_v8_binding_for_genesis(genesis_meta(BITS)?.hash);
        Ok(Self {
            _root: root,
            _binding: poseidon2_v8_verifier::install_poseidon2_v8_test_binding(production),
            config: test_config(&path.join("node"), BITS, "safe", false),
            keys: path.join("keys"),
        })
    }

    fn open(&self, force_full: bool) -> Result<Arc<NativeNode>> {
        // As in reopen_after_sled_release_for_test, retry only a transient
        // file lock on macOS. Never retry validation or corruption errors.
        for attempt in 0..100 {
            let result = NativeNode::open_with_restart(
                self.config.clone(),
                Some(self.keys.clone()),
                force_full,
            );
            if attempt < 99
                && result.as_ref().is_err_and(|err| {
                    err.chain()
                        .any(|cause| cause.to_string().contains("could not acquire lock"))
                })
            {
                std::thread::sleep(Duration::from_millis(2));
                continue;
            }
            return result;
        }
        unreachable!()
    }

    fn check(
        &self,
        tip: &NativeBlockMeta,
        full: bool,
        expected_replays: u64,
    ) -> Result<Arc<NativeNode>> {
        let node = self.open(full)?;
        assert_eq!(node.best_meta(), *tip);
        assert_eq!(
            node.startup_v8_scratch_block_replay_invocations
                .load(Ordering::Relaxed),
            expected_replays
        );
        Ok(node)
    }
}

fn tag(node: &NativeNode) -> Result<sled::IVec> {
    Ok(node.meta_tree.get(TAG)?.expect("verified restart tag"))
}

fn mine_reward(node: &NativeNode, height: u64) -> Result<NativeBlockMeta> {
    let reward = test_poseidon2_v8_coinbase_action(
        consensus::reward::block_subsidy(height),
        0x31c0 + height,
    );
    let _coinbase = poseidon2_v8_verifier::install_poseidon2_v8_test_coinbase(reward);
    let work = node.prepare_work()?;
    assert_eq!(work.tx_count, 1);
    let seal = mine_native_round(work.clone(), 0).expect("reward seal");
    Ok(node.import_mined_block(&work, seal)?.expect("reward block"))
}

#[test]
fn verified_restart_advances_before_shutdown_and_agrees_with_forced_replay() -> Result<()> {
    let mut fixture = Fixture::new()?;
    fixture.config = test_mining_config(&fixture.config.base_path, BITS, "safe", false);
    let node = fixture.open(false)?;
    mine_reward(&node, 1)?;
    let first = tag(&node)?;
    let tip = mine_reward(&node, 2)?;
    let second = tag(&node)?;
    assert_ne!(
        first, second,
        "the tag must advance without a shutdown callback"
    );
    let rows = snapshot_native_database_trees(&node.db);
    drop(node);

    let resumed = fixture.check(&tip, false, 0)?;
    assert_eq!(snapshot_native_database_trees(&resumed.db), rows);
    drop(resumed);
    let audited = fixture.check(&tip, true, tip.height)?;
    assert_eq!(snapshot_native_database_trees(&audited.db), rows);
    drop(audited);
    fixture.check(&tip, false, 0)?;
    Ok(())
}

#[test]
fn missing_corrupted_and_stale_tags_fall_back_to_full_verification() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    mine_empty_native_block(&node);
    let stale = tag(&node)?;
    let tip = mine_empty_native_block(&node);
    let mut corrupt = tag(&node)?.to_vec();
    corrupt[0] ^= 1;
    drop(node);
    for replacement in [Some(corrupt), Some(stale.to_vec()), None] {
        let node = fixture.check(&tip, false, 0)?;
        match replacement {
            Some(value) => node.meta_tree.insert(TAG, value)?,
            None => node.meta_tree.remove(TAG)?,
        };
        node.db.flush()?;
        drop(node);
        fixture.check(&tip, false, tip.height)?;
    }
    fixture.check(&tip, false, 0)?;
    Ok(())
}

#[test]
fn foreign_or_insecure_authentication_key_cannot_authorize_restart() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    let tip = mine_empty_native_block(&node);
    drop(node);
    fixture.check(&tip, false, 0)?;

    let key = fixture.keys.join("validation.key");
    assert_eq!(fs::metadata(&key)?.permissions().mode() & 0o077, 0);
    let mut foreign = fs::read(&key)?;
    foreign[0] ^= 1;
    fs::write(&key, &foreign)?;
    fixture.check(&tip, false, tip.height)?;
    fixture.check(&tip, false, 0)?;

    fs::set_permissions(&key, fs::Permissions::from_mode(0o644))?;
    fixture.check(&tip, false, tip.height)?;
    assert_eq!(fs::read(&key)?, foreign);
    fs::set_permissions(&key, fs::Permissions::from_mode(0o600))?;
    let other = fixture.keys.join("original");
    fs::rename(&key, &other)?;
    std::os::unix::fs::symlink(&other, &key)?;
    fixture.check(&tip, false, tip.height)?;
    assert!(key.is_symlink());
    assert_eq!(fs::read(&other)?, foreign);
    Ok(())
}

#[test]
fn restart_rejects_changed_historical_v8_row_beneath_unchanged_tip() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    let first = mine_empty_native_block(&node);
    let tip = mine_empty_native_block(&node);
    drop(node);
    let node = fixture.check(&tip, false, 0)?;
    // Leave both the V8 tip and the checkpoint untouched. A verifier that
    // only checked the final roots would miss this older record.
    let key = [b"canonical_block_v1/".as_slice(), &first.hash].concat();
    let mut bytes = node.poseidon2_v8_tree.get(&key)?.expect("V8 row").to_vec();
    bytes[0] ^= 1;
    node.poseidon2_v8_tree.insert(&key, bytes)?;
    node.db.flush()?;
    drop(node);
    let err = fixture.open(false).err().expect("V8 mismatch must reject");
    assert!(format!("{err:#}").contains("V8 rows differ"), "{err:#}");
    Ok(())
}

#[test]
fn restart_rejects_changed_interior_reward_under_the_original_header() -> Result<()> {
    let mut fixture = Fixture::new()?;
    fixture.config = test_mining_config(&fixture.config.base_path, BITS, "safe", false);
    let node = fixture.open(false)?;
    let mut first = mine_reward(&node, 1)?;
    let tip = mine_reward(&node, 2)?;
    drop(node);
    let node = fixture.check(&tip, false, 0)?;
    let substitute = test_poseidon2_v8_coinbase_action(consensus::reward::block_subsidy(1), 0xd1ff);
    replace_single_action_body_with_exact_decodable_substitute(&mut first, &substitute);
    persist_block_record(&node.block_tree, &first)?;
    drop(node);
    let err = fixture
        .open(false)
        .err()
        .expect("changed action must reject");
    assert!(
        format!("{err:#}").contains("extrinsics_root_mismatch"),
        "{err:#}"
    );
    Ok(())
}

#[test]
fn stale_tag_and_matching_diagnostic_rows_do_not_authorize_replacement_proof() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    let genesis = node.best_meta();
    let original = mine_empty_native_block(&node);
    let original_tag = tag(&node)?;
    let binding = test_poseidon2_v8_binding_for_genesis(genesis.hash);
    let actions = vec![test_source_context_invalid_poseidon2_v8_action(binding, 1)];
    let planned = plan_materialized_action_effects(
        &node.da_ciphertext_tree,
        &test_state(genesis.clone()),
        &actions,
    )?;
    let mut replacement = mined_child_with_actions(&genesis, 1, BITS, 11, actions.clone());
    let (checkpoint, value, marker, digest) =
        test_mined_checkpoint_rows(&genesis, &mut replacement, &actions, &planned);
    assert_ne!(original.hash, replacement.hash);
    persist_block(
        &node.meta_tree,
        &node.height_tree,
        &node.block_tree,
        &replacement,
    )?;
    node.meta_tree.insert(checkpoint, value)?;
    node.meta_tree.insert(marker, digest)?;
    node.db.flush()?;
    assert_eq!(tag(&node)?, original_tag);
    drop(node);
    let err = fixture
        .open(false)
        .err()
        .expect("the exact V8 verifier must reject");
    assert!(
        format!("{err:#}").contains("SMZ9 proof rejected"),
        "{err:#}"
    );
    Ok(())
}

#[test]
fn synchronized_batch_advances_the_verified_checkpoint() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    let genesis = node.best_meta();
    let first = mined_empty_child(&genesis, 1, BITS, 901);
    let second = mined_empty_child(&first, 2, BITS, 902);
    assert_eq!(
        node.commit_sync_tip_extension_batch(&[first, second.clone()])?,
        2
    );
    drop(node);
    fixture.check(&second, false, 0)?;
    fixture.check(&second, true, second.height)?;
    Ok(())
}

#[test]
fn restarted_replica_switches_to_the_winning_branch_and_rejects_old_tag() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    let (canonical, side) = mine_ordered_empty_native_fork(&node, BITS, 1);
    assert!(!node.import_announced_block(side[1].clone())?);
    let old_tag = tag(&node)?;
    drop(node);

    let node = fixture.check(&canonical[1], false, 0)?;
    let winner = mined_empty_child_for_chain(&side, BITS, 512);
    assert!(node.import_announced_block(winner.clone())?);
    assert_eq!(node.hash_by_height(1)?, Some(side[1].hash));
    // Model recovery with a stale receipt even if the reorg wrote a new one.
    node.meta_tree.insert(TAG, old_tag)?;
    node.db.flush()?;
    drop(node);

    let audited = fixture.check(&winner, false, winner.height)?;
    assert_eq!(audited.hash_by_height(1)?, Some(side[1].hash));
    drop(audited);
    fixture.check(&winner, false, 0)?;
    Ok(())
}

#[test]
fn advancing_the_checkpoint_does_not_certify_an_unrelated_durable_row() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    let first = mine_empty_native_block(&node);
    drop(node);
    let node = fixture.check(&first, false, 0)?;
    let previous = tag(&node)?;
    // The next commit must update the trusted image from its verified plan.
    // Rescanning and signing the live tree here would certify the extra row.
    node.poseidon2_v8_tree.insert(b"unrelated", b"extra")?;
    mine_empty_native_block(&node);
    assert_ne!(tag(&node)?, previous);
    drop(node);
    let err = fixture.open(false).err().expect("unexpected durable state");
    assert!(format!("{err:#}").contains("V8 rows differ"), "{err:#}");
    Ok(())
}

#[test]
fn interrupted_publication_cannot_advance_the_restart_tag() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    let parent = mine_empty_native_block(&node);
    let previous = tag(&node)?;
    let child = mined_empty_child(&parent, 2, BITS, 73);
    // The block transaction has been flushed, but publication fails its
    // final consistency check. Recovery must earn a new tag by full replay.
    node.fail_next_canonical_readback
        .store(true, Ordering::Release);
    let err = node.import_announced_block(child.clone()).unwrap_err();
    assert!(format!("{err:#}").contains("readback"), "{err:#}");
    assert!(node.ensure_native_storage_healthy().is_err());
    assert_eq!(tag(&node)?, previous);
    drop(node);
    fixture.check(&child, false, child.height)?;
    fixture.check(&child, false, 0)?;
    Ok(())
}

#[test]
fn fast_restart_preserves_non_genesis_parent_for_competing_announcement() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    let mut chain = vec![node.best_meta()];
    for height in 1..=2 {
        let child = mined_empty_child_for_chain(&chain, BITS, height);
        assert!(node.import_announced_block(child.clone())?);
        chain.push(child);
    }
    let stamp = chain[2].timestamp_ms + consensus::reward::TARGET_BLOCK_INTERVAL_MS;
    let mut winner = mined_empty_child_for_chain_at(&chain, BITS, 100, stamp);
    let mut loser = mined_empty_child_for_chain_at(&chain, BITS, 200, stamp);
    if native_meta_better_than(&loser, &winner) {
        std::mem::swap(&mut winner, &mut loser);
    }
    assert!(node.import_announced_block(loser.clone())?);
    drop(node);
    let node = fixture.check(&loser, false, 0)?;
    assert!(node.import_announced_block(winner.clone())?);
    assert_eq!(node.best_meta(), winner);
    drop(node);
    fixture.check(&winner, true, winner.height)?;
    fixture.check(&winner, false, 0)?;
    Ok(())
}

#[test]
fn missing_or_changed_saved_parent_cannot_be_reused() -> Result<()> {
    let fixture = Fixture::new()?;
    let node = fixture.open(false)?;
    mine_empty_native_block(&node);
    let tip = mine_empty_native_block(&node);
    let key = [b"native.restart.parent.v1/".as_slice(), &1u64.to_be_bytes()].concat();
    let mut value = node.meta_tree.get(&key)?.expect("saved parent").to_vec();
    value[0] ^= 1;
    node.meta_tree.insert(&key, value)?;
    node.db.flush()?;
    drop(node);
    let node = fixture.check(&tip, false, tip.height)?;
    node.meta_tree.remove(&key)?;
    node.db.flush()?;
    drop(node);
    fixture.check(&tip, false, tip.height)?;
    fixture.check(&tip, false, 0)?;
    Ok(())
}

#[test]
fn chain_stats_matches_native_records_and_preserves_storage_across_restart() -> Result<()> {
    let mut fixture = Fixture::new()?;
    fixture.config = test_mining_config(&fixture.config.base_path, BITS, "safe", false);
    let node = fixture.open(false)?;
    let method = "hegemon_chainStats";
    for policy in [RpcMethodPolicy::Safe, RpcMethodPolicy::PublicSubmit] {
        assert!(native_rpc_methods(policy).contains(&method));
    }
    assert!(!native_rpc_methods(RpcMethodPolicy::Pool).contains(&method));
    assert!(dispatch_rpc_method(&node, method, json!([1])).is_err());
    let initial = dispatch_rpc_method(&node, method, json!([]))?;
    assert_eq!(initial["height"], 0);
    assert_eq!(initial["note_leaves"], 0);
    assert_eq!(initial["nullifiers"], 0);
    assert_eq!(initial["shielded_set_bytes"], 0);
    let genesis = node.block_tree.get(node.best_meta().hash)?.unwrap().len();
    assert_eq!(initial["canonical_block_bytes"], genesis);
    let one = mine_reward(&node, 1)?;
    let two = mine_reward(&node, 2)?;
    let rows = snapshot_native_database_trees(&node.db);
    let current = dispatch_rpc_method(&node, method, json!([]))?;
    assert_eq!(current["hash"], hex32(&two.hash));
    assert_eq!(current["height"], 2);
    assert_eq!(
        current["canonical_block_bytes"],
        genesis
            + node.block_tree.get(one.hash)?.unwrap().len()
            + node.block_tree.get(two.hash)?.unwrap().len()
    );
    assert_eq!(current["database_bytes"], initial["database_bytes"]);
    assert!(current["database_bytes"].as_u64().unwrap() > 0);
    assert_eq!(
        current["shielded_set_bytes"],
        current["note_leaves"].as_u64().unwrap() * 56
    );
    assert_eq!(current, dispatch_rpc_method(&node, method, json!([]))?);
    assert_eq!(rows, snapshot_native_database_trees(&node.db));
    drop(node);
    let reopened = fixture.open(false)?;
    let again = dispatch_rpc_method(&reopened, method, json!([]))?;
    for key in [
        "height",
        "hash",
        "note_leaves",
        "nullifiers",
        "shielded_set_bytes",
        "canonical_block_bytes",
    ] {
        assert_eq!(again[key], current[key]);
    }
    Ok(())
}
