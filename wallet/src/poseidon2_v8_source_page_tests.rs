use super::*;
use protocol_shielded_pool::private_spend_transport as transport;
use rand::{rngs::StdRng, SeedableRng};

fn source() -> LaunchWalletContext {
    LaunchWalletContext::new(
        hex::decode("6ff3d5d269d67175f7572bda1ee0e12bd3c3e2859f6a57a8f6688e52f9a8f11c")
            .unwrap().try_into().unwrap(),
        hex::decode("25650fe1ceeb2ce946fbab2d3a3b5d7f0c624f4d9832879fdae2e60d8f6202b3")
            .unwrap().try_into().unwrap(),
        hex::decode("0e8fa5bcb81df5a4479e9b7004d2ee4eec5bc96c33a65436c30a28a52f48476c84315a64770e934af82f9cd9be006b99679a5e016ead8ac3227b946f0d221823")
            .unwrap().try_into().unwrap(),
        1, None,
    ).unwrap()
}

fn blocks(context: LaunchWalletContext, length: u64) -> Vec<Poseidon2V8CanonicalBlock> {
    let hash = |h: u64| {
        if h == 0 {
            return context.genesis_hash();
        }
        let mut hash = [8; 32];
        hash[..8].copy_from_slice(&h.to_le_bytes());
        hash
    };
    (1..=length)
        .map(|height| Poseidon2V8CanonicalBlock {
            height,
            hash: hash(height),
            parent_hash: hash(height - 1),
            action_bytes: vec![],
        })
        .collect()
}

#[test]
fn prepared_rewards_match_serial_through_maturity() {
    let context = source();
    let keys = crate::RootSecret::from_bytes([47; 32]).derive();
    let issued = IssuedPrivateSpendAddresses::default();
    let mut blocks = blocks(context, protocol_versioning::COINBASE_MATURITY);
    let note = crate::poseidon2_v8_coinbase::build_poseidon2_v8_coinbase_args(
        &keys.poseidon2_v8_address(0).unwrap().shielded_address(),
        50,
        &mut StdRng::seed_from_u64(73),
    )
    .unwrap()
    .miner_note;
    blocks[0]
        .action_bytes
        .push(crate::poseidon2_v8_sync::tests::one_note_reward_action(
            note,
        ));
    let mut serial = Poseidon2V8WalletState::default();
    let (stable, root) = context.source_genesis_roots().unwrap();
    serial
        .ensure_launch_genesis(context.genesis_hash(), stable, root)
        .unwrap();
    let mut prepared = serial.clone();
    for chunk in blocks.chunks(32) {
        let page = prepare_source_page(chunk, context, Some((&keys, &issued)), 4).unwrap();
        for (block, receipt) in chunk.iter().zip(page) {
            assert!(std::ptr::eq(block, receipt.block()));
            let expected = serial
                .apply_private_spend_source_block(block, Some(&keys), context)
                .unwrap();
            let (delta, notes) = receipt.apply(&mut prepared, Some(&keys)).unwrap();
            assert_eq!(expected, delta);
            assert!(notes.is_empty());
        }
    }
    assert_eq!(prepared, serial);
    assert_eq!(prepared.owned_notes.len(), 1);
    assert_eq!(prepared.owned_notes[0].position, 0);
}

#[test]
fn preparation_checks_every_proof_and_apply_still_checks_order_and_scan_mode() {
    let context = source();
    let mut blocks = blocks(context, 3);
    let mut mirror = Poseidon2V8WalletState::default();
    let (stable, root) = context.source_genesis_roots().unwrap();
    mirror
        .ensure_launch_genesis(context.genesis_hash(), stable, root)
        .unwrap();
    let mut receipts = prepare_source_page(&blocks, context, None, 3)
        .unwrap()
        .into_iter();
    let first = receipts.next().unwrap();
    assert!(receipts.next().unwrap().apply(&mut mirror, None).is_err());
    let keys = crate::RootSecret::from_bytes([9; 32]).derive();
    assert!(first.apply(&mut mirror, Some(&keys)).is_err());
    assert!(mirror.blocks.is_empty());
    drop(receipts);

    let mut wrong = context;
    wrong.genesis_hash[0] ^= 1;
    assert!(prepare_source_page(&blocks, wrong, None, 4).is_err());
    let public = transport::PublicStatement {
        relation_digest: transaction_circuit::private_spend::relation_digest()[..48]
            .try_into()
            .unwrap(),
        chain_id: context.chain_id(),
        reference_parent_hash: blocks[0].hash,
        reference_parent_height: 1,
        merkle_root: root,
        fee: 0,
        nullifiers: [[2; 7], [3; 7]],
        commitments: [[4; 7], [5; 7]],
        ciphertext_commitments: [ciphertext_hash_bytes(&[0; transport::CIPHERTEXT_BYTES]); 2],
        secret_release: 0,
        released_secret: [0; 32],
    };
    // Exact framing with a four-byte marker instead of a valid proof.
    blocks[1]
        .action_bytes
        .push(private_spend_journal_framing_fixture(&public));
    let expected = Poseidon2V8WalletState::verify_private_spend_source_block(&blocks[1], context)
        .unwrap_err()
        .to_string();
    blocks[1].action_bytes.push(vec![0]);
    blocks[2].action_bytes.push(vec![0]);
    for workers in [1, 3, usize::MAX] {
        let error = prepare_source_page(&blocks, context, None, workers)
            .err()
            .unwrap();
        assert_eq!(error.to_string(), expected);
    }
}

#[test]
fn restore_promotions_change_precedence_only_between_blocks() {
    let mut registry = IssuedPrivateSpendAddresses::default();
    registry.record_issued(9);
    registry.restore_search = Some((1, 8));
    let errors = |index| (index, Err(WalletError::UnknownDiversifier(index)));
    let decision = |candidates, registry: &mut IssuedPrivateSpendAddresses| {
        let mut trials = BlockTrials {
            solo_height: None,
            outputs: vec![OutputTrial {
                slot: 0,
                commitment: [1; 7],
                found: None,
                restore_candidates: candidates,
            }],
        };
        match trials.resolve_restore(registry) {
            Err(WalletError::UnknownDiversifier(index)) => index,
            _ => panic!("expected the first trial's derivation error"),
        }
    };
    assert_eq!(
        decision(vec![errors(9), errors(1), errors(7)], &mut registry),
        9
    );
    assert_eq!(decision(vec![errors(1), errors(7)], &mut registry), 1);
    registry.record_issued(7);
    assert_eq!(
        decision(vec![errors(9), errors(1), errors(7)], &mut registry),
        7
    );
    assert_eq!(decision(vec![errors(1), errors(7)], &mut registry), 7);
}

#[test]
fn parallel_encrypted_trials_match_live_discovery_and_reject_occurrence_drift() {
    use synthetic_crypto::private_note_encryption::{PrivateNoteCiphertext, PrivateNoteContext};
    use transaction_circuit::private_spend::{note_commitment, Note};
    // The encrypted output is real. The proof marker exercises only the
    // retained projection and trial functions, never a source receipt.
    struct Fixture(StdRng);
    impl rand_core09::RngCore for Fixture {
        fn next_u32(&mut self) -> u32 {
            rand::RngCore::next_u32(&mut self.0)
        }
        fn next_u64(&mut self) -> u64 {
            rand::RngCore::next_u64(&mut self.0)
        }
        fn fill_bytes(&mut self, bytes: &mut [u8]) {
            rand::RngCore::fill_bytes(&mut self.0, bytes)
        }
    }
    impl rand_core09::CryptoRng for Fixture {}

    let (keys, _, payload, _) = crate::private_spend::refund_custody_tests::fixture();
    let context = LaunchWalletContext::new([1; 32], [2; 32], [3; 64], 1, 100).unwrap();
    let relation_digest = transaction_circuit::private_spend::relation_digest()[..48]
        .try_into()
        .unwrap();
    let n = &payload.note;
    let commitment = note_commitment(Note {
        value: n.value,
        asset_id: n.asset_id,
        recipient_key: n.recipient_key,
        authorization_key: n.authorization_key,
        rho: n.rho,
        randomness: n.randomness,
    })
    .unwrap();
    let mut bytes = [0; 56];
    for (dest, limb) in bytes.chunks_exact_mut(8).zip(commitment) {
        dest.copy_from_slice(&limb.to_le_bytes());
    }
    let chain_id = context.chain_id();
    let index = payload.recipient_index;
    let encrypted = PrivateNoteCiphertext::encrypt(
        &keys.poseidon2_v8_address(index).unwrap().public_key(),
        &PrivateNoteContext::new(relation_digest, chain_id, 1, bytes).unwrap(),
        &payload.encode(chain_id).unwrap(),
        &mut Fixture(StdRng::seed_from_u64(47)),
    )
    .unwrap();
    let foreign = [0; transport::CIPHERTEXT_BYTES];
    let public = transport::PublicStatement {
        relation_digest,
        chain_id,
        reference_parent_hash: context.genesis_hash(),
        reference_parent_height: 0,
        merkle_root: empty_note_root(),
        fee: 0,
        nullifiers: [[11; 7], [12; 7]],
        commitments: [[13; 7], commitment],
        ciphertext_commitments: [
            ciphertext_hash_bytes(&foreign),
            ciphertext_hash_bytes(encrypted.as_bytes()),
        ],
        secret_release: 0,
        released_secret: [0; 32],
    };
    let carrier = transport::encode(&public, [&foreign, encrypted.as_bytes()], b"SMZL").unwrap();
    let mut blocks = blocks(context, 2);
    blocks[0]
        .action_bytes
        .push(encode_private_spend_candidate_action(context, &carrier).unwrap());
    let mut issued = IssuedPrivateSpendAddresses::default();
    issued.restore_search = Some((1, index));
    let decoded =
        transport::decode_exact(private_spend_expected(context).unwrap(), &carrier).unwrap();
    let root = PrivateSpendScanner::new(&keys, &issued);
    let jobs = ordered_parallel_map(&[&decoded, &decoded], 2, |decoded| {
        scan_action(decoded, &root, None)
    })
    .unwrap();
    // Both workers scan the same range. Concurrent first use may race, but
    // the next action must reuse all keys and produce the same candidates.
    let stats = root.trial_stats();
    assert_eq!(stats.0, index as usize + 1);
    assert!((stats.0..=2 * stats.0).contains(&stats.1));
    let warm = scan_action(&decoded, &root, None).unwrap();
    assert_eq!(stats, root.trial_stats());
    for outputs in jobs.iter().chain([&warm]) {
        assert!(outputs[0].restore_candidates.is_empty());
        assert_eq!(outputs[1].restore_candidates.len(), 1);
        let (found, result) = &outputs[1].restore_candidates[0];
        assert_eq!(*found, index);
        assert_eq!(result.as_ref().unwrap().address_index, index);
    }
    let mut trials = BlockTrials {
        solo_height: None,
        outputs: jobs.into_iter().next().unwrap().into(),
    };
    let mut registry = issued.clone();
    trials.resolve_restore(&mut registry).unwrap();
    assert!(registry.contains(index));
    assert!(!issued.contains(index));
    let block = &blocks[0];
    let mut mirror = Poseidon2V8WalletState::default();
    mirror
        .ensure_launch_genesis(context.genesis_hash(), [0; 7], empty_note_root())
        .unwrap();
    mirror
        .apply_launch_block_for_retained_test(block, Some(&keys), context)
        .unwrap();
    let expected = mirror
        .recover_private_spend_block(block, &keys, &issued, context)
        .unwrap();
    let recover = |outputs: Vec<OutputTrial>| {
        mirror.recover_private_spend_occurrences(
            block,
            0,
            &keys,
            PrivateTrials::Prepared(outputs.into_iter()),
            None,
            context,
        )
    };
    assert!(recover(Vec::new()).is_err());
    let mut corrupt = BlockTrials {
        solo_height: None,
        outputs: scan_action(&decoded, &PrivateSpendScanner::new(&keys, &registry), None)
            .unwrap()
            .into(),
    };
    corrupt.resolve_restore(&mut registry).unwrap();
    corrupt.outputs[0].commitment[0] ^= 1;
    assert!(recover(corrupt.outputs).is_err());
    let actual = recover(trials.outputs).unwrap();
    assert_eq!(actual.len(), 1);
    assert_eq!(actual[0].position, 1);
    assert_eq!(
        bincode::serialize(&actual).unwrap(),
        bincode::serialize(&expected).unwrap()
    );
}
