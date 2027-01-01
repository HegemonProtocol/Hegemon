# Expose mainnet shielded and storage statistics

## Purpose / Big Picture

A dashboard should be able to ask a node for the size of the shielded set and distinguish it from block storage and the local database. A single read should identify the canonical tip it describes, without downloading wallet history or publishing individual notes.

## Progress

- [x] (2027-01-01 23:44 UTC) Trace the native RPC dispatcher, canonical block records and V8 state.
- [x] (2027-01-01 23:51 UTC) Implement a read-only method and document the units and exclusions.
- [x] (2027-01-01 23:56 UTC) Build the release node and exercise changed tips, measured bytes, restarts and RPC access on isolated test databases.

## Surprises & Discoveries

Legacy wallet indexes can be empty while V8 rewards and spends are present. The existing storage footprint reports entry counts and no byte measurement.

## Decision Log

Use the V8 note cursor and canonical spent keys. Count one fixed-width digest per note and per nullifier. Reuse the exact block record lengths already visited at startup. Cache aggregate values in memory, outside consensus. Report the node's sled size separately, as local telemetry.

## Outcomes & Retrospective

The release node builds with the locked dependencies. Eighteen targeted tests passed, including reorganization, restart, V8 nullifier and public RPC policy checks. The change introduces no stored counters, new dependency or database migration.

## Context and Orientation

The canonical chain is the node's current winning path from genesis to its tip. A V8 leaf is an appended note commitment. It remains in the tree after a spend. A nullifier is a public value recorded to prevent a second spend. The logical size counts the encoded values once each, excluding supporting storage.

The Rust service is in node/src/native. storage.rs loads the canonical path. poseidon2_v8_state.rs maintains the typed note tree and canonical nullifiers. rpc.rs dispatches methods registered in util.rs. A reorganization can replace a block without changing the height.

## Plan of Work

Anchor the counters to block hashes, reuse unchanged history and retry if canonical publication races a read. Report unavailable state as an error. Restrict disk measurement to the open chain database and rate-limit that measurement. Add regression tests and a documented example.

## Concrete Steps

From the repository root run cargo test --locked --release -p hegemon-node --lib chain_stats and cargo build --locked --release -p hegemon-node --bin hegemon-node. On a synchronized mainnet observer query hegemon_latestBlock and hegemon_chainStats with empty parameter arrays.

## Validation and Acceptance

Compare tip identities, verify the byte equation, test fork replacement and repeated reads, and compare database bytes with the node's local storage. A read must never open a new state store, write a row or affect fork choice.

## Idempotence and Recovery

All counters are disposable. Reopening reconstructs them from existing verified data. Older clients and nodes keep the prior APIs. No migration or consensus activation is necessary.

## Artifacts and Notes

The extended command was `cargo test --locked --release -p hegemon-node --lib -- chain_stats typed_v8_reorg_and_fresh_replay rpc_policy_gates public_rpc_formal_ restart_tests::`. It returned 18 passed and 0 failed. The restart test compares saved tree rows directly before and after sampling. The reorganization test observes two nullifiers on the replacement branch and zero after disconnecting it.

## Interfaces and Dependencies

Use the existing sled API, serde_json and native synchronization primitives. Return integer counts and bytes plus a canonical height and hash. Database size may be unavailable.

Revision of 2027-01-01 records the implemented bounded suffix cache and the test results so the checks can be reproduced.
