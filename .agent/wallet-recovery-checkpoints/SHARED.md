# Checkpoint shared native wallet sync

This living execution plan follows .agent/PLANS.md.

## Purpose and context

AsyncWalletSyncEngine shares a WalletStore with readers, address issuance and
payments. Keeping an exclusive writer across network calls would block those
operations. Preserve the complete published wallet between RPC requests while
grouping the same verified pages as the private-spend CLI. A concurrent wallet
write must never be replaced by an older replay.

## Progress

- [x] (2026-12-24 03:22Z) Reviewed publication and reconciliation paths.
- [x] (2026-12-24 04:03Z) Stage only mutable journals and guard publication against a changed store.
- [x] (2026-12-24 04:09Z) Verify cancellation, interleaved writes, final hash and reorg handling.
- [x] (2026-12-28) Protect target selection and common-ancestor rollback from overlapping writes.

## Surprises & Discoveries

Source pages already run parallel preparation and serial reconciliation in one
transaction. The sync cursor is currently written in a separate transaction.

A scan waiting for a common ancestor can outlive a second scan that has
already published the replacement branch. Starting the writer check only
after rollback lets the older scan detach that branch before it notices.

## Decision Log

Reuse one snapshot of the mutable V8 journals per checkpoint. Swap the candidate
into the wallet only while holding the existing state lock. Keep keys in the
store. Reject the pending suffix after another writer publishes. Save the final
cursor and journals together after confirming the node hash. Avoid holding a
mutex or buffering unbounded RPC pages between requests.

## Plan of work and interfaces

Implement the shared replay in wallet/src/store/shared_replay.rs. Reuse the
checked page code and checkpoint interval in wallet/src/store. Capture the
tip height and writer generation before requesting the target. In
wallet/src/async_sync.rs, carry that guard through pending refresh, ancestor
lookup, rollback and replay. Check and refresh the generation under the
state lock for each write. Keep direct wallet calls immediate and keep
network and proof validation unchanged.

## Concrete steps and validation

From the repository root run

    cargo test --locked --release -p wallet -p walletd
    cargo check --locked -p wallet --features private-spend-dev-artifacts
    bash scripts/check_formal_core.sh checker

Use temporary wallets. Compare staged pages with immediate application and
inspect both the live store and a reopened copy across an interleaved issuance,
a failed verification and a completed sync.

## Idempotence and recovery

Drop any uncommitted suffix on cancellation or error and retry sync from the
last durable prefix. Reopen after filesystem errors. Never retry a submission.

## Outcomes & Retrospective

The release suites passed 473 tests with 16 ignored by default. The shared
replay regressions exercise a 64-block catch-up, a fork, a bad page, a failed
final write, concurrent address issuance and a scripted two-page RPC session
whose final node hash changes. Only the previously published prefix can be
read after failure. Both checks of a competing issuance rejected the stale sync
and the newly issued address survived reopen and retry.

Development-feature and minimal library checks passed. The Lean library and
the formal-core checker built and passed their respective checks. Generate
the wallet vectors in formal/lean with lake exe gen_ciphertext_archive_boundary_vectors,
gen_wallet_output_batch_vectors, gen_note_commitment_input_vectors and
gen_note_ciphertext_wire_vectors. Supply the resulting files through the
corresponding HEGEMON_LEAN_*_VECTORS environment variables. The wire test
was run separately with that input. The source fingerprint for the formal
ciphertext privacy review changed. The wallet baseline and review records
require separate review as documented in METHODS.md. This work does not
modify approval or distribution checks.

Initial revision documents the extra concurrency requirement of shared sync.
