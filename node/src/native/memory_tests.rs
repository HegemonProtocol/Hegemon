//! Structural memory tests. These check ownership of historical action bodies,
//! not allocator behavior or a bound on process RSS.
use super::*;

#[test]
fn startup_snapshot_streams_historical_bodies_and_rejects_changed_rows() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let pow_bits = 0x207f_ffff;
    let config = test_mining_config(tmp.path(), pow_bits, "safe", false);
    let production = test_poseidon2_v8_binding_for_genesis(genesis_meta(pow_bits)?.hash);
    let _binding = poseidon2_v8_verifier::install_poseidon2_v8_test_binding(production);
    let node = NativeNode::open(config.clone())?;
    let mut expected = vec![node.best_meta()];
    for height in 1..=4 {
        let reward = test_poseidon2_v8_coinbase_action(
            consensus::reward::block_subsidy(height),
            0xc01d + height,
        );
        let _coinbase = poseidon2_v8_verifier::install_poseidon2_v8_test_coinbase(reward);
        let work = node.prepare_work()?;
        let seal = mine_native_round(work.clone(), 0).expect("easy reward seal");
        let block = node.import_mined_block(&work, seal)?.expect("reward block");
        assert_eq!(block.height, height);
        assert!(!block.action_bytes.is_empty());
        expected.push(block);
    }

    let snapshot = validate_loaded_block_indexes_for_network(
        expected.last().unwrap(),
        &node.meta_tree,
        &node.height_tree,
        &node.block_tree,
        pow_bits,
        &config.network,
    )?;
    assert_eq!(snapshot.blocks().len(), expected.len());
    assert_eq!(snapshot.record_digests().len(), expected.len());
    for (index, original) in expected.iter().enumerate() {
        let header = &snapshot.blocks()[index];
        assert_eq!(header.hash, original.hash);
        if index + 1 < expected.len() {
            assert_eq!(header.action_bytes.capacity(), 0);
        } else {
            assert_eq!(header, original);
        }
        assert_eq!(
            snapshot.record_digests()[index],
            native_startup_record_digest(&bincode::serialize(original)?)
        );
        assert_eq!(&snapshot.load(index)?, original);
    }

    // Neither an unchanged header nor an unchanged sled key licenses a
    // different action body on a subsequent startup pass.
    let mut changed = expected[1].clone();
    changed.action_bytes[0][0] ^= 1;
    node.block_tree
        .insert(changed.hash, bincode::serialize(&changed)?)?;
    let error = snapshot.load(1).unwrap_err();
    assert!(error.to_string().contains("startup block changed"));
    assert!(validate_loaded_bridge_replay_state(&snapshot, &PersistentKeySet48::new()).is_err());
    node.block_tree.remove(changed.hash)?;
    let error = snapshot.load(1).unwrap_err();
    assert!(error.to_string().contains("missing startup block"));
    assert!(snapshot.load(expected.len()).is_err());
    Ok(())
}
