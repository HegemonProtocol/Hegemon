//! Checkpoints are trusted, authenticated local snapshots. The synthetic
//! blocks below use the release authority, including real reward ownership.
use super::{tests::release_rpc_fixture, NativeScanRoute, Poseidon2V8CanonicalBlock, WalletStore};
use crate::poseidon2_v8_coinbase::build_poseidon2_v8_coinbase_args;
use crate::poseidon2_v8_sync::tests::one_note_reward_action;
use rand::{rngs::StdRng, SeedableRng};
use std::fs;

fn block(height: u64, parent_hash: [u8; 32], tag: u8) -> Poseidon2V8CanonicalBlock {
    Poseidon2V8CanonicalBlock {
        height,
        hash: [tag; 32],
        parent_hash,
        action_bytes: vec![],
    }
}

fn reward(store: &WalletStore, chain: [u8; 32], height: u64) -> Vec<u8> {
    let address = store
        .derived_keys()
        .unwrap()
        .unwrap()
        .solo_payout_keys(chain, height)
        .poseidon2_v8_address(0)
        .unwrap()
        .shielded_address();
    one_note_reward_action(
        build_poseidon2_v8_coinbase_args(&address, 37, &mut StdRng::seed_from_u64(height))
            .unwrap()
            .miner_note,
    )
}

#[test]
fn birthday_restore_trims_newer_history_then_rescans_payments_and_replacements() {
    let (config, params, genesis, chain) = release_rpc_fixture();
    let NativeScanRoute::Source(token) =
        NativeScanRoute::source(&config, &params, genesis, 3).unwrap()
    else {
        unreachable!()
    };
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("backup");
    let dest = temp.path().join("restore");
    let first = block(1, genesis, 1);
    let second = block(2, first.hash, 2);
    let original = WalletStore::create_full_at_tip(&path, "test", genesis, 2, second.hash).unwrap();
    let stage = original.start_fresh_birth_scan(&token).unwrap();
    let h0 = fs::read(&path).unwrap();
    stage.apply_page(&[first, second.clone()], &token).unwrap();
    assert_eq!(fs::read(&path).unwrap(), h0);
    let original = stage.finish().unwrap();
    let at_birth = original.poseidon2_v8_tip().unwrap();
    let mut third = block(3, second.hash, 3);
    third.action_bytes.push(reward(&original, chain, 3));
    original
        .apply_private_spend_source_block(&third, &token)
        .unwrap();
    let expected = original.private_spend_balance().unwrap();
    assert_eq!(expected.immature_coinbase.atoms, 37);
    drop(original);

    let before = fs::read(&path).unwrap();
    let backup = WalletStore::open_read_only(&path, "test").unwrap();
    assert_eq!(backup.private_spend_birthday_height().unwrap(), Some(2));
    let anchor = Some((&token, Some(second.hash)));
    assert!(backup
        .recover_private_spend_snapshot(&path, "test", 20, anchor)
        .is_err());
    let (restored, checkpoint) = backup
        .recover_private_spend_snapshot(&dest, "new", 20, anchor)
        .unwrap();
    assert_eq!(checkpoint, Some(2));
    assert_eq!(restored.poseidon2_v8_tip().unwrap(), at_birth);
    assert_eq!(
        restored
            .private_spend_balance()
            .unwrap()
            .immature_coinbase
            .atoms,
        0
    );
    drop(restored);
    let restored = WalletStore::open(&dest, "new").unwrap();
    assert_eq!(
        restored.private_spend_restore_search().unwrap(),
        Some((1, 20))
    );
    assert_eq!(restored.private_spend_birthday_height().unwrap(), None);
    restored
        .apply_private_spend_source_page(&[third], &token)
        .unwrap();
    assert_eq!(restored.private_spend_balance().unwrap(), expected);

    // A fork can pay these keys even below their original creation height.
    restored.rollback_poseidon2_v8_to(0, genesis).unwrap();
    let mut replacement = block(1, genesis, 9);
    replacement.action_bytes.push(reward(&restored, chain, 1));
    restored
        .apply_private_spend_source_page(&[replacement], &token)
        .unwrap();
    assert_eq!(
        restored
            .private_spend_balance()
            .unwrap()
            .immature_coinbase
            .atoms,
        37
    );
    for (label, hash) in [("absent", None), ("fork", Some([99; 32]))] {
        let (reset, height) = backup
            .recover_private_spend_snapshot(
                temp.path().join(label),
                "new",
                20,
                Some((&token, hash)),
            )
            .unwrap();
        assert_eq!(height, None);
        assert!(reset.pinned_launch_context().unwrap().is_none());
        assert_eq!(reset.poseidon2_v8_canonical_hash(0).unwrap(), None);
    }
    assert_eq!(fs::read(&path).unwrap(), before);
}

#[test]
fn birthday_restore_rejects_other_network_and_never_skips_an_owned_prefix() {
    let (config, params, genesis, chain) = release_rpc_fixture();
    let NativeScanRoute::Source(token) =
        NativeScanRoute::source(&config, &params, genesis, 1).unwrap()
    else {
        unreachable!()
    };
    let dir = tempfile::tempdir().unwrap();
    for kind in ["wrong", "unverified", "missing", "owned"] {
        let path = dir.path().join(kind);
        let original = if kind == "missing" {
            WalletStore::create_full_if_missing(&path, "test").unwrap()
        } else {
            let network = if kind == "wrong" { [7; 32] } else { genesis };
            WalletStore::create_full_at_tip(&path, "test", network, 1, [1; 32]).unwrap()
        };
        if kind == "owned" {
            original
                .initialize_private_spend_source_context(&token)
                .unwrap();
            let mut owned = block(1, genesis, 1);
            owned.action_bytes.push(reward(&original, chain, 1));
            original
                .apply_private_spend_source_block(&owned, &token)
                .unwrap();
            assert_eq!(
                original
                    .private_spend_balance()
                    .unwrap()
                    .immature_coinbase
                    .atoms,
                37
            );
        }
        drop(original);
        let original = WalletStore::open_read_only(&path, "test").unwrap();
        let dest = path.with_extension("new");
        let result = original.recover_private_spend_snapshot(
            &dest,
            "new",
            20,
            Some((&token, Some([1; 32]))),
        );
        if kind == "wrong" {
            assert!(result.is_err());
            assert!(!dest.exists());
        } else {
            let (reset, height) = result.unwrap();
            assert_eq!(height, None);
            assert_eq!(reset.poseidon2_v8_canonical_hash(0).unwrap(), None);
        }
    }
}

#[test]
fn source_page_write_failure_restores_the_complete_previous_snapshot() {
    let (config, params, genesis, chain) = release_rpc_fixture();
    let NativeScanRoute::Source(token) =
        NativeScanRoute::source(&config, &params, genesis, 2).unwrap()
    else {
        unreachable!()
    };
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("wallet");
    let previous = temp.path().join("saved");
    let store = WalletStore::create_full_if_missing(&path, "test").unwrap();
    store
        .initialize_private_spend_source_context(&token)
        .unwrap();
    let mut first = block(1, genesis, 1);
    first.action_bytes.push(reward(&store, chain, 1));
    let page = [first, block(2, [1; 32], 2)];
    let before = fs::read(&path).unwrap();
    assert!(store.apply_private_spend_source_page(&[], &token).is_err());
    assert!(store
        .apply_private_spend_source_page(&vec![page[0].clone(); 33], &token)
        .is_err());
    fs::rename(&path, &previous).unwrap();
    fs::create_dir(&path).unwrap(); // A staged file cannot replace a directory.
    assert!(store
        .apply_private_spend_source_page(&page, &token)
        .is_err());
    assert_eq!(store.poseidon2_v8_tip().unwrap().height, 0);
    assert_eq!(
        store
            .private_spend_balance()
            .unwrap()
            .immature_coinbase
            .atoms,
        0
    );
    fs::remove_dir(&path).unwrap();
    fs::rename(&previous, &path).unwrap();
    assert_eq!(fs::read(&path).unwrap(), before);
    store
        .apply_private_spend_source_page(&page, &token)
        .unwrap();
    drop(store);
    let reopened = WalletStore::open_read_only(&path, "test").unwrap();
    assert_eq!(reopened.poseidon2_v8_tip().unwrap().height, 2);
    assert_eq!(
        reopened
            .private_spend_balance()
            .unwrap()
            .immature_coinbase
            .atoms,
        37
    );
}

#[test]
fn private_spend_replay_groups_real_source_pages_and_defers_exact_final_boundary() {
    let (config, params, genesis, chain) = release_rpc_fixture();
    let NativeScanRoute::Source(token) =
        NativeScanRoute::source(&config, &params, genesis, 64).unwrap()
    else {
        unreachable!()
    };
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("replay");
    let immediate_path = temp.path().join("pages");
    let store = WalletStore::create_full_if_missing(&path, "test").unwrap();
    store
        .initialize_private_spend_source_context(&token)
        .unwrap();
    fs::copy(&path, &immediate_path).unwrap();
    let immediate = WalletStore::open(&immediate_path, "test").unwrap();
    let mut blocks: Vec<_> = (1..=64u8)
        .map(|h| block(h.into(), if h == 1 { genesis } else { [h - 1; 32] }, h))
        .collect();
    blocks[0].action_bytes.push(reward(&store, chain, 1));
    let mut durable = fs::read(&path).unwrap();
    let mut replay = store.start_private_spend_replay(64).unwrap();
    let mut immediate_bytes = 0;
    let mut replay_bytes = 0;
    for page in blocks.chunks(4) {
        let expected = immediate
            .apply_private_spend_source_page(page, &token)
            .unwrap();
        immediate_bytes += fs::metadata(&immediate_path).unwrap().len();
        assert_eq!(replay.apply_source_page(page, &token).unwrap(), expected);
        let current = fs::read(&path).unwrap();
        if page.last().unwrap().height == 32 {
            assert!(current != durable);
            replay_bytes += current.len() as u64;
            durable = current;
        } else {
            assert!(current == durable);
        }
    }
    // A changed final hash must leave the last intermediate checkpoint intact.
    assert!(replay.finish([99; 32]).is_err());
    assert!(fs::read(&path).unwrap() == durable);
    let store = WalletStore::open(&path, "test").unwrap();
    assert_eq!(store.poseidon2_v8_tip().unwrap().height, 32);
    assert_eq!(
        store
            .private_spend_balance()
            .unwrap()
            .immature_coinbase
            .atoms,
        37
    );
    let mut replay = store.start_private_spend_replay(64).unwrap();
    replay.apply_source_page(&blocks[32..], &token).unwrap();
    assert!(fs::read(&path).unwrap() == durable);
    let store = replay.finish([64; 32]).unwrap();
    replay_bytes += fs::metadata(&path).unwrap().len();
    eprintln!("64 blocks, four per page: immediate={immediate_bytes} replay={replay_bytes} encrypted bytes");
    assert!(replay_bytes * 4 < immediate_bytes);
    assert_eq!(
        store.poseidon2_v8_tip().unwrap(),
        immediate.poseidon2_v8_tip().unwrap()
    );
    assert_eq!(
        store.private_spend_balance().unwrap(),
        immediate.private_spend_balance().unwrap()
    );
    drop(store);
    let reader = WalletStore::open_read_only(&path, "test").unwrap();
    assert_eq!(
        reader.poseidon2_v8_tip().unwrap(),
        immediate.poseidon2_v8_tip().unwrap()
    );
    assert!(reader.start_private_spend_replay(65).is_err());
}

#[test]
fn shared_replay_hides_unpublished_rewards_and_resumes_after_a_fork() {
    let (config, params, genesis, chain) = release_rpc_fixture();
    let route = NativeScanRoute::source(&config, &params, genesis, 64).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("wallet");
    let store = WalletStore::create_full(&path, "test").unwrap();
    route.initialize(&store, genesis).unwrap();
    let mut blocks: Vec<_> = (1..=64u8)
        .map(|h| block(h.into(), if h == 1 { genesis } else { [h - 1; 32] }, h))
        .collect();
    blocks[0].action_bytes.push(reward(&store, chain, 1));
    let mut saved = fs::read(&path).unwrap();
    let mut replay = store.start_shared_replay(64).unwrap();
    for page in blocks.chunks(4) {
        let h = page[0].height;
        route
            .process_page(&store, Some(&mut replay), genesis, page, h, (64, [64; 32]))
            .unwrap();
        let visible = if h + 3 >= 32 { 32 } else { 0 };
        assert_eq!(store.poseidon2_v8_tip().unwrap().height, visible);
        assert_eq!(
            store
                .private_spend_balance()
                .unwrap()
                .immature_coinbase
                .atoms,
            if visible == 0 { 0 } else { 37 }
        );
        if h + 3 == 32 {
            let current = fs::read(&path).unwrap();
            assert!(current != saved);
            saved = current;
        }
        assert!(fs::read(&path).unwrap() == saved);
        assert_eq!(store.last_synced_height().unwrap(), 0);
    }
    assert!(replay.finish([99; 32]).is_err());
    assert!(fs::read(&path).unwrap() == saved);
    drop(store);

    let store = WalletStore::open(&path, "test").unwrap();
    assert_eq!(store.poseidon2_v8_tip().unwrap().height, 32);
    store.rollback_poseidon2_v8_to(30, [30; 32]).unwrap();
    let fork = [block(31, [30; 32], 71), block(32, [71; 32], 72)];
    let mut replay = store.start_shared_replay(32).unwrap();
    route
        .process_page(
            &store,
            Some(&mut replay),
            genesis,
            &fork,
            31,
            (32, [72; 32]),
        )
        .unwrap();
    assert_eq!(store.poseidon2_v8_tip().unwrap().height, 30);
    replay.finish([72; 32]).unwrap();
    drop(store);
    let reopened = WalletStore::open(&path, "test").unwrap();
    assert_eq!(reopened.last_synced_height().unwrap(), 32);
    assert_eq!(reopened.last_synced_block_hash().unwrap(), Some([72; 32]));
    assert_eq!(reopened.poseidon2_v8_tip().unwrap().block_hash, [72; 32]);
    assert_eq!(
        reopened
            .private_spend_balance()
            .unwrap()
            .immature_coinbase
            .atoms,
        37
    );
}

#[test]
fn historical_replay_can_checkpoint_inside_the_last_page_but_defers_the_target() {
    let route = NativeScanRoute::Historical { chain_id: [7; 32] };
    let genesis = [1; 32];
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("wallet");
    let store = WalletStore::create_full(&path, "test").unwrap();
    route.initialize(&store, genesis).unwrap();
    let blocks = (1..=33u8)
        .map(|h| block(h.into(), [h; 32], h + 1))
        .collect::<Vec<_>>();
    let mut replay = store.start_shared_replay(33).unwrap();
    for page in [&blocks[..2], &blocks[2..]] {
        route
            .process_page(
                &store,
                Some(&mut replay),
                genesis,
                page,
                page[0].height,
                (33, [34; 32]),
            )
            .unwrap();
    }
    assert!(replay.finish([99; 32]).is_err());
    let saved = WalletStore::open_read_only(&path, "test").unwrap();
    assert_eq!(saved.poseidon2_v8_tip().unwrap().height, 32);
    assert_eq!(saved.last_synced_block_hash().unwrap(), None);
}

#[test]
fn shared_replay_never_overwrites_concurrent_issuance() {
    let (config, params, genesis, _) = release_rpc_fixture();
    let route = NativeScanRoute::source(&config, &params, genesis, 2).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("wallet");
    let store = WalletStore::create_full(&path, "test").unwrap();
    route.initialize(&store, genesis).unwrap();
    let first = [block(1, genesis, 1)];
    let second = [block(2, [1; 32], 2)];
    let selecting_target = store.prepare_shared_replay().unwrap();
    let mut partial = store.start_shared_replay(2).unwrap();
    let mut complete = store.start_shared_replay(1).unwrap();
    route
        .process_page(&store, Some(&mut partial), genesis, &first, 1, (2, [2; 32]))
        .unwrap();
    route
        .process_page(
            &store,
            Some(&mut complete),
            genesis,
            &first,
            1,
            (1, [1; 32]),
        )
        .unwrap();
    let issued = std::thread::scope(|scope| {
        scope
            .spawn(|| store.next_private_spend_address().unwrap())
            .join()
            .unwrap()
    });
    let saved = fs::read(&path).unwrap();
    assert!(matches!(
        selecting_target.pin_target(2, &Default::default()),
        Err(crate::error::WalletError::InvalidState(
            "wallet changed during sync, retry"
        ))
    ));
    assert!(route
        .process_page(
            &store,
            Some(&mut partial),
            genesis,
            &second,
            2,
            (2, [2; 32])
        )
        .is_err());
    assert!(complete.finish([1; 32]).is_err());
    assert!(fs::read(&path).unwrap() == saved);
    drop(partial);
    drop(store);
    let store = WalletStore::open(&path, "test").unwrap();
    assert_eq!(store.poseidon2_v8_tip().unwrap().height, 0);
    assert_eq!(
        store
            .private_spend_address(issued.diversifier_index)
            .unwrap(),
        issued
    );
    let mut retry = store.start_shared_replay(1).unwrap();
    route
        .process_page(&store, Some(&mut retry), genesis, &first, 1, (1, [1; 32]))
        .unwrap();
    retry.finish([1; 32]).unwrap();
    assert_eq!(
        store
            .next_private_spend_address()
            .unwrap()
            .diversifier_index,
        issued.diversifier_index + 1
    );
}

#[test]
fn shared_replay_rolls_back_a_bad_page_cancellation_and_failed_save() {
    let (config, params, genesis, chain) = release_rpc_fixture();
    let route = NativeScanRoute::source(&config, &params, genesis, 2).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("wallet");
    let store = WalletStore::create_full(&path, "test").unwrap();
    route.initialize(&store, genesis).unwrap();
    let mut first = block(1, genesis, 1);
    first.action_bytes.push(reward(&store, chain, 1));
    let mut bad = block(2, [1; 32], 2);
    bad.action_bytes.push(vec![0xff]);
    let saved = fs::read(&path).unwrap();
    let balance = store.private_spend_balance().unwrap();
    let start = |height| {
        let mut replay = store.start_shared_replay(height).unwrap();
        route
            .process_page(
                &store,
                Some(&mut replay),
                genesis,
                std::slice::from_ref(&first),
                1,
                (height, [height as u8; 32]),
            )
            .unwrap();
        replay
    };
    drop(start(2));
    let mut replay = start(2);
    assert!(route
        .process_page(&store, Some(&mut replay), genesis, &[bad], 2, (2, [2; 32]))
        .is_err());
    drop(replay);
    assert!(fs::read(&path).unwrap() == saved);
    let replay = start(1);
    let previous = dir.path().join("saved");
    fs::rename(&path, &previous).unwrap();
    fs::create_dir(&path).unwrap();
    assert!(replay.finish([1; 32]).is_err());
    assert_eq!(store.poseidon2_v8_tip().unwrap().height, 0);
    assert_eq!(store.private_spend_balance().unwrap(), balance);
    assert_eq!(store.last_synced_height().unwrap(), 0);
    assert_eq!(store.last_synced_block_hash().unwrap(), None);
    assert!(fs::read(&previous).unwrap() == saved);

    // Rename never installed the candidate. Restore the test path and
    // verify the same open writer can retry the failed save.
    fs::rename(&path, dir.path().join("blocked")).unwrap();
    fs::rename(&previous, &path).unwrap();
    start(1).finish([1; 32]).unwrap();
    assert_eq!(store.last_synced_block_hash().unwrap(), Some([1; 32]));
}

#[tokio::test]
async fn shared_replay_requires_reopen_after_uncertain_publication() {
    use crate::async_sync::AsyncWalletSyncEngine;
    use crate::node_rpc::NodeRpcClient;
    use crate::WalletError::StoreReopenRequired;
    use std::sync::Arc;

    let (config, params, genesis, chain) = release_rpc_fixture();
    let route = NativeScanRoute::source(&config, &params, genesis, 33).unwrap();
    for target in [32u64, 33] {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("wallet");
        let store = Arc::new(WalletStore::create_full(&path, "test").unwrap());
        route.initialize(&store, genesis).unwrap();
        let mut blocks: Vec<_> = (1..=32u8)
            .map(|h| block(h.into(), if h == 1 { genesis } else { [h - 1; 32] }, h))
            .collect();
        blocks[0].action_bytes.push(reward(&store, chain, 1));
        let original = fs::read(&path).unwrap();
        let concurrent = store.start_shared_replay(0).unwrap();
        let mut replay = store.start_shared_replay(target).unwrap();
        store.fail_next_wallet_finalization();
        let page = route.process_page(
            &store,
            Some(&mut replay),
            genesis,
            &blocks,
            1,
            (target, [target as u8; 32]),
        );
        if target == 32 {
            // The last page waits for the hash check even at the interval.
            page.unwrap();
            assert!(fs::read(&path).unwrap() == original);
            assert!(matches!(
                replay.finish([32; 32]),
                Err(StoreReopenRequired(_))
            ));
        } else {
            // The same page is an intermediate checkpoint for target 33.
            assert!(matches!(page, Err(StoreReopenRequired(_))));
            drop(replay);
        }
        let installed = fs::read(&path).unwrap();
        assert_ne!(installed, original);
        assert!(matches!(
            concurrent.finish(genesis),
            Err(StoreReopenRequired(_))
        ));
        assert!(matches!(
            store.private_spend_balance(),
            Err(StoreReopenRequired(_))
        ));
        assert!(matches!(
            store.next_private_spend_address(),
            Err(StoreReopenRequired(_))
        ));

        // HTTP construction is lazy. All sync modes must reject this
        // handle before trying to reach a node or waiting for a new head.
        let client = NodeRpcClient::connect("http://127.0.0.1:1").await.unwrap();
        let engine = AsyncWalletSyncEngine::new(Arc::new(client), store.clone());
        assert!(matches!(
            engine.sync_once().await,
            Err(StoreReopenRequired(_))
        ));
        assert!(matches!(
            engine.run_continuous(|_| unreachable!()).await,
            Err(StoreReopenRequired(_))
        ));
        assert!(matches!(
            engine.run_continuous_finalized(|_| unreachable!()).await,
            Err(StoreReopenRequired(_))
        ));
        assert!(fs::read(&path).unwrap() == installed);
        drop(engine);
        drop(store);

        let reopened = WalletStore::open(&path, "test").unwrap();
        assert_eq!(reopened.poseidon2_v8_tip().unwrap().height, 32);
        assert_eq!(
            reopened
                .private_spend_balance()
                .unwrap()
                .immature_coinbase
                .atoms,
            37
        );
        assert_eq!(
            reopened.last_synced_block_hash().unwrap(),
            (target == 32).then_some([32; 32])
        );
        reopened
            .start_shared_replay(32)
            .unwrap()
            .finish([32; 32])
            .unwrap();
        assert_eq!(reopened.last_synced_height().unwrap(), 32);
    }
}
