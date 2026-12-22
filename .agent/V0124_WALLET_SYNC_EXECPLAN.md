# Accelerate native PrivateSpend wallet sync for v0.12.4

This living ExecPlan follows .agent/PLANS.md. Work from v0.12.3 (da3923ead3a1496654495909ddb0b590c12aa4e3). Keep changes local and wallet-only. Nothing here authorizes publication, node changes or deployment.

## Purpose / Big Picture

A native wallet owner should get the same spendable history faster, including after restoring a backup. Independent work can use a bounded number of CPU cores. One verified page can be written as one encrypted snapshot. An opt-in same-network restore can reuse the verified state from a trusted encrypted backup at the time the keys were created. No customer wallet, seed or passphrase is needed to demonstrate any of these changes.

## Progress

- [x] 2026-12-22 02:51 UTC. Isolated the release source and inspected the native scan, backup format, authorization and recovery rules.
- [x] 2026-12-22 02:54 UTC. Started v0.12.3 on a disposable recovery fixture against the existing loopback node with the target pinned to H5200.
- [x] 2026-12-22 03:00 UTC. Integrated ordered page commits and opt-in backup recovery.
- [x] 2026-12-22 03:07 UTC. Added per-action worker scheduling, failure, rollback and payment tests, shared bounds and usage docs. Changed Rust files pass pinned rustfmt.
- [x] 2026-12-22 03:20 UTC. Both release baselines verified the pinned chain and reopened cleanly.
- [x] 2026-12-22 03:28 UTC. Built wallet, private-spend and walletd with Rust 1.91.1. The optimized wallet suites passed 447 tests and skipped 15. The separate real two-proof recovery and spend test passed in 61.94 s.
- [x] 2026-12-22 03:42 UTC. Completed all six timings and the separate V22 cross-version reopen check.
- [x] 2026-12-22 03:43 UTC. Recorded the measured costs, scope and limitations in wallet/benchmarks/v0.12.4-sync.md.

## Surprises & Discoveries

The node already serves up to 32 complete blocks per request. WalletStore still clones the mirror and publishes the whole encrypted file for every ordinary block. Connected creation defers publication but still replays history. Format 22 allows either birthday metadata or a recovery search in v0.12.3. Busy ranges can pack three proofs into one block, so parallel work is scheduled per action. The mirror contains the checkpoint and the undo journal needed to preserve spending witnesses across reorganizations.

## Decision Log

- 2026-12-22, Codex. Reuse the existing source authority, transaction proof verifier, recipient cryptography, RPC and encrypted file publisher. Only wallet scheduling and checkpoint granularity need to change.
- 2026-12-22, Codex. Keep default network-reset recovery intact. Require explicit trust in an authenticated same-chain creation checkpoint for faster restore. A height alone does not establish prior roots, rewards or ownership.

- 2026-12-22, Codex. Keep the existing encrypted file format. A restored wallet uses its ordinary synced tip and retains search bounds. Keep the original backup for another fast restore. Recovery ranges added manually still require full recovery.

## Outcomes & Retrospective

The [local comparison](../wallet/benchmarks/v0.12.4-sync.md) shows a 5,200-block rescan falling from 1,356.26 to 649.77 seconds with four workers. Peak RSS rose from 174 to 399 MiB. The H900 backup reached H1000 in 17.14 seconds including checkpoint restore, versus 81.77 seconds for the release. No live payments were sent.

The tests cover independent proof rejection, real payment/spend replay, ownership promotion order, queued rewards, failed publication before rename and forks inside a page and across a birthday. A wallet candidate and local tests do not qualify a network release. The inherited encrypted publisher can report an error after atomic rename but before directory sync. Reopen after I/O errors to reconcile with the complete snapshot that is actually visible.

## Context and Orientation

wallet/src/bin/private_spend.rs and wallet/src/async_sync.rs fetch canonical block ranges from a trusted full node. wallet/src/poseidon2_v8_launch_sync.rs verifies their contents and updates a local summary of the chain called a mirror. wallet/src/store.rs reconciles ownership, reservations and application journals and atomically publishes encrypted snapshots. wallet/src/store/private_spend_birthday.rs guards the one-shot scan of a newly created wallet. The birthday is the block observed immediately before generating new random keys.

## Plan of Work

In launch_sync, separate independent checks from ordered state transitions. In the store share the existing binding and reconciliation code between single-block and page paths. Stage one transaction per source page, allowing a failed page to be retried from the last complete snapshot. Connect both native callers. In recovery accept only a suitable authenticated mirror trimmed to the verified creation block and discard later activity. Keep full recovery available. Document the controls, tests and measurements.

## Concrete Steps

From this checkout run cargo build --locked --release -p wallet --bin wallet --bin private-spend --no-default-features --features rpc-client, cargo build --locked --release -p walletd --bin walletd, cargo test --locked --release -p wallet -p walletd and git diff --check. Use python3 -B scripts/bench_private_spend_sync.py --help to see the disposable fixture and loopback options. Run both binaries against the same pinned fixture. Expect identical tip and balance and timing records for each scan.

## Validation and Acceptance

Compare page and sequential results. Reject a bad suffix without exposing an earlier change. Reopen and retry, check reorganizations, missing birthdays, wrong chains, recovery search bounds and preservation of the original file. Test one and multiple workers. Compare full recovery and trusted checkpoint recovery separately. Check the changed paths for protocol, cryptography, lockfile or node edits.

## Idempotence and Recovery

Use a private temporary directory for each benchmark fixture. Never point a benchmark at an existing user backup. Recovery must refuse existing destinations. On interruption resume from the last published page. For a full rescan use the original backup and a new destination without the birthday option.

## Artifacts and Notes

Local benchmark logs live outside the checkout under /private/tmp/hegemon-v0124-evidence/bench. Keep wallet files and credentials out of reports.

## Interfaces and Dependencies

Use the standard library and existing locked crates. WalletStore::apply_private_spend_source_page accepts a slice of canonical blocks and a source authority and returns ordered sync deltas. Only launch_sync constructs checked prepared blocks. HEGEMON_WALLET_SCAN_WORKERS bounds CPU work. The CLI accepts bootstrap-recover --use-birthday.

Initial revision, 2026-12-22. Captures release boundaries and the comparison method before integration.

Integration revision, 2026-12-22. Recorded action density and the compatibility choice. See METHODS.md for the exact benchmark command sequence. The shorter fixture uses a creation checkpoint at H900 and a target at H1000 to measure a nonempty suffix.

Validation revision, 2026-12-22. Added test results and documented the distinction between a failed staging write and a failure after the snapshot has been renamed. The two baseline formatting differences are in unchanged asset_recovery_store.rs and poseidon2_v8_reservations.rs.

Results revision, 2026-12-22. Closed the measured milestones after checking pinned hashes, identical full-run RPC counts and the live V22 readback. Remaining work for any future release includes independent review and normal release qualification.
