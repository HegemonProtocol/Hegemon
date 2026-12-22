# Reuse decryption keys across PrivateSpend output trials


Maintain this living plan under `.agent/PLANS.md`.

## Purpose / Big Picture


A full wallet checks both encrypted outputs of every PrivateSpend payment against its own addresses. An unrelated output requires checking every address. Reusing a derived key within a block reduces this work while keeping the same list of incoming payments. The release-mode test below measures the scan with synthetic keys and payments. It needs neither a node nor a real wallet.

## Progress


- [x] (2026-12-22 19:54Z) Traced root, restore, and solo payout recovery in the isolated v0.12.3 fixture and read the design and methods.
- [x] (2026-12-22 19:55Z) Added a bounded block scanner with independent root and payout caches.
- [x] (2026-12-22 19:57Z) Compared recovered data and context rejection, exercised rollback and restore, and measured synthetic batches.
- [x] (2026-12-22 19:58Z) Documented scope and results.
- [x] (2026-12-22 20:27Z) Port to v0.12.4 worker pages and check live and prepared recovery, source promotion order, and release builds.

## Surprises & Discoveries


The restore interval adds up to 1,024 trials, separate from the issued set. Some entries can already be issued. The older contiguous range and sparse entries can be much larger. The limit must apply only to retention. Every eligible address must still be tried in order.

## Decision Log


On 2026-12-22 Codex chose to reuse the existing zeroizing ML-KEM-1024 secret wrapper. The underlying library's parsed key has optional zeroization disabled in the locked dependency graph. Keep parsing and standard decapsulation exactly as before. Store each retained secret in its own heap allocation to avoid moving its bytes as the index grows. A 256-entry root cap bounds retained secret bytes to 811,008, plus one 3,168-byte payout key when selected. Keep the existing single-output public API as the uncached comparison.

## Outcomes & Retrospective


On v0.12.4 the combined wallet and walletd suite passed 461 tests. Two opt-in tests also passed. Batches of two unrelated outputs ran 1.34–1.37 times as fast. With 16 unrelated outputs, the ratio reached 2.03–2.05. These are local measurements of trial recovery. Storage, synchronization, network and proof costs are outside the test. A real wallet may stop early after a match and still derives address material for ownership checks. The benchmark compares the cached scanner with the uncached single-output path in the same build. This work conveys no production qualification.

## Context and Orientation


In `wallet/src/private_spend.rs`, a trial derives an address key, decrypts a 2,608-byte ciphertext and checks the recipient, policy authority and note commitment. A commitment is the public digest identifying the hidden note. The root wallet's registry includes issued addresses and an optional range searched during restore. A solo mining payout uses a separate key derived for one chain and height, with its own index zero. `wallet/src/poseidon2_v8_launch_sync.rs` visits both outputs in ledger order. The store later saves discoveries and rolls back notes when a block leaves the selected chain.

## Plan of Work


First introduce a block-local scanner in `wallet/src/private_spend.rs`. Borrow immutable keys and the registry for its lifetime. Derive keys only as the scan reaches an address and retain the first 256. Continue with ordinary uncached derivation beyond the limit. Use separate scanners in `recover_private_spend_occurrences`, keeping the same root-first and ordinary-only payout rules.

Next extend `wallet/src/private_spend_tests.rs` with deterministic, encrypted fixtures. Compare both paths for successful recoveries, rejected contexts and unrelated outputs, including sparse issuance, restore overlap, two identities and hits past the retention cap. Use the existing mirror tests to check restarted restores, changes of canonical chain, and rollback. Add an opt-in timing test and document interpretation in `METHODS.md` and lifetime in `DESIGN.md`.

## Concrete Steps


Run from the repository root with the pinned Rust toolchain and locally available dependencies. Use an isolated target directory and check disk space before compilation.

    df -h /private/tmp
    export CARGO_TARGET_DIR="$(mktemp -d)/target"
    cargo test --locked --offline --release -j 5 -p wallet -p walletd --no-fail-fast -- --test-threads=4
    RAYON_NUM_THREADS=4 cargo test --locked --offline --release -p wallet --lib solo_recovery_source_proof_spends_child -- --ignored
    cargo check --locked --offline --release -p wallet --lib
    cargo build --locked --offline --release -p wallet --bin wallet --bin private-spend --no-default-features --features rpc-client
    cargo build --locked --offline --release -p walletd --bin walletd
    cargo test --locked --offline --release -j 5 -p wallet --lib private_spend_block_scan_benchmark -- --ignored --nocapture

## Validation and Acceptance


The wallet and walletd suites must pass, including loopback RPC fixtures and the parallel restore test. Run the synthetic proof test and opt-in benchmark separately. Results, including zero-value notes and exact encoded payloads, must match the single-output path. The test must exercise reuse and verify bounded retention and recovery past the cap. The benchmark must report paired times for 1, 8, 64 and 256 addresses with a fresh scanner per batch. Treat timings as measurements for this machine and workload, separate from full wallet synchronization.

## Idempotence and Recovery


Tests use deterministic synthetic inputs and temporary stores. Repeat the failing test after a correction. No migration is necessary. Dropping a scanner on success or error releases its keys. A serial block gets new scanners. Parallel workers share a scanner only for one immutable page.

## Artifacts and Notes


The release build used Rust 1.91.1 on macOS arm64. The opt-in test used identical unrelated encrypted outputs for each path. Each line gives a ratio of two medians after warmup, using nine paired samples with alternating order. The timer includes creating and dropping the cache. The units are microseconds per batch.

    addresses    outputs    uncached us    cached us    speedup
            1          2          148.5        110.1      1.35x
            1         16         1184.8        581.1      2.04x
            8          2         1250.9        930.6      1.34x
            8         16         9971.2       4871.8      2.05x
           64          2        10709.3       7803.2      1.37x
           64         16        85169.6      41989.0      2.03x
          256          2        42970.6      31998.8      1.34x
          256         16       344584.1     169011.7      2.04x

    wallet and walletd      461 passed, 0 failed, 16 ignored
    two-proof recovery        1 passed, 0 failed
    synthetic benchmark       1 passed, 0 failed

The first sandboxed run stopped after three loopback listeners were denied by the host. All three passed with local socket access. Fourteen unrelated ignored cases remained outside these runs. The wallet library check and release builds for wallet, private-spend and walletd passed with existing warnings. These results are local to macOS arm64.

Build logs and target files belong in scratch space only.

## Interfaces and Dependencies


Use a crate-private `PrivateSpendScanner` borrowing `DerivedKeys` and `IssuedPrivateSpendAddresses`. Its recovery method accepts the existing digest, chain, slot, commitment and ciphertext and returns the same optional recovered note or wallet error. Keep `recover_private_spend_note` callable unchanged. The zeroizing `MlKemSecretKey` comes from `crypto/src/ml_kem.rs`. No new libraries, protocols, wire bytes, wallet fields or external services are needed.

Revision on 2026-12-22. Recorded the initial scan scope and validation plan before implementation.

Revision on 2026-12-22. Added completed checks and reproducible timing evidence to distinguish the trial workload from a full wallet synchronization.

Revision on 2026-12-22. The official v0.12.4 source at 590a90a85dd9ce17e547fc1f3f726cc05007cd62 changed the preparation path. In wallet/src/poseidon2_v8_source_page.rs, share lazy slots among workers within a page. Preserve every eligible restore candidate until the existing ordered pass resolves it. Keep child and root identities separate. Live recovery in wallet/src/poseidon2_v8_launch_sync.rs uses the same scanner for one block. Prepared blocks carry no keys. Competing first derivations can duplicate work, but only one zeroizing key per slot remains.
