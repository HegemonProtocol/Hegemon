# Place startup replay on the node data volume

This ExecPlan follows `.agent/PLANS.md` and is a living document.

## Purpose

Every native V8 startup independently re-verifies all canonical blocks from genesis and compares the reconstructed state byte-for-byte with durable state. The temporary Sled database holding the reconstruction defaults to `/dev/shm` on Linux when no path is set. That filesystem is typically memory-backed, so a long history can prevent restarts even when the node's data volume has free space. Move the scratch database to a fresh private directory inside the configured `--base-path`, with cleanup on normal return and error. The independently verified replay and exact comparison must remain intact.

## Progress

- [x] (2026-12-27) Confirm the active code path and Sled 0.34.7 behavior; branch independently from `HegemonProtocol/Hegemon` main at `bc5864c5`.
- [x] (2026-12-27) Implement exclusively created per-attempt directory on the configured data volume and explicit Sled path.
- [x] (2026-12-27) Add direct filesystem and actual startup regressions, including unsuccessful startup and old scratch isolation; extend disposable real funded-spend lifecycle to restart after mining a genuine proof.
- [x] (2026-12-27) Build and test the candidate; review exact replay calls and record results. Release build and replay regressions passed, full clean rerun passed.
- [x] (2026-12-27) Review the patch for publication as a separate pull request; strict source and formal qualification gates remain unchanged.

## Surprises & Discoveries

Sled, pinned to 0.34.7 in `Cargo.lock`, chooses `/dev/shm/pagecache.tmp.*` for a pathless temporary DB on Linux. The full canonical replay store persists per-block note state (frontier, bounded root history and pending reward queue), so even reward-only history uses roughly 26 KB of logical records per block after maturity. This is not a measurement of actual allocated memory or disk use.

The fresh build environment does not permit system package installation; `make setup` fails before toolchain installation. Use a checksum-verified local Rust 1.91.1 toolchain and available system libraries rather than changing the repository dependencies or toolchain.

## Decision Log

The node's existing configured base path is the explicit scratch-volume selection; no extra option or dependency is necessary. An exclusive random directory with owner-only Unix permissions and a drop guard prevents adoption of stale or precreated files. Close the tree and database handles before cleanup. Never search for or delete other scratch directories: a forced exit can leave an old attempt, which operators can remove while the node is stopped and after identifying it. No fallback to memory storage. The node can still exhaust the chosen filesystem or memory in other startup paths; this change does not claim bounded memory or constant-time replay. No consensus, wire, canonical data format, proof, Lean or release policy change is intended.

## Plan of work

In `node/src/native/node_impl.rs`, implement the directory guard and use it in `reconcile_poseidon2_v8_canonical_history`, keeping each existing replay, catch-up and row-comparison call unchanged. Direct tests prove explicit database file placement, fresh directory creation, isolation, permission and cleanup and error propagation. Existing actual node restart tests in `node/src/native/tests.rs` prove successful state reconstruction and rejection of an invalid proof despite matching local diagnostics; augment them to check scratch cleanup and an abandoned directory is untouched. Update `DESIGN.md` and `METHODS.md` for operational requirements and tests.

## Validation and acceptance

From the repo root run `make node` and `cargo test --locked --release -p hegemon-node --lib startup_replay_scratch`, then the actual startup reward and invalid-proof regressions and the default node library suite. Also run `cargo test --locked --release -p hegemon-node --features solo-payout-rehearsal --lib restored_wallet_spends_mature_solo_rewards -- --ignored` to reopen a real 122-block Development history containing a genuine private-spend proof. The test directory is a disposable base path, not an existing user data store. Node startup must still verify every block and reject the invalid proof. No real network connection, deployment or publish step is part of this test. Check `git diff --check`; formal and release source-control gates are intentionally not altered. A new source baseline and independent qualification remain required for release.

## Outcomes & Retrospective

The pinned Rust 1.91.1 release `make node` build passed. The startup-focused run passed 28 tests, zero failed and one ignored (requires a retained public replay fixture), including exact file placement, no reuse and both real node restart regressions. The genuine 122-block disposable Development payment lifecycle successfully reopened after mining the real private-spend proof, compared typed state and proof count, confirmed the full replay count and scratch cleanup (48.26 seconds). All 14 formal governance tests passed. The strict release source gate refused `release control mismatch DESIGN.md` and the formal blueprint rejected changed `policy_inputs_blake3`, as expected for source-bound evidence; no approvals were refreshed. First broad default library run: 1,095 passed, 1 failed, 19 ignored. The sole failure was an existing legacy restart test whose canonical Sled database file lock was still held before V8 replay started. The same binary passed that isolated test immediately. A full rerun without concurrent compilation passed 1,096 tests, zero failed and 19 ignored in 51.45 seconds. No data-format, consensus or Lean edits; `git diff --check` and the unchanged Cargo.lock check passed. Maintain the existing full replay and exact durable row comparison. Independent review and new node-source qualification remain prerequisites; no live network or release was attempted.
