# Recover a verified native node on v0.12.6

Maintain this plan according to .agent/PLANS.md. Work is local without authority to deploy or publish node binaries.

## Purpose / Big Picture

A verified laptop or operator node should be able to restart without proving the same history again, even when the previous process was killed. Operators can keep full verification or enable authenticated reuse with a separate private directory. The fast path must be earned on this machine and must never cause a different block to pass live verification.

## Progress

- [x] 2026-12-30 16:54 UTC. Clone tag bc270d4c3d, isolate a public chain copy and start v0.12.3 baseline.
- [x] 2026-12-30 16:57 UTC. Identify retained full body vectors and sled caches. Introduce bounded body loads.
- [x] 2026-12-30 17:14 UTC. Implement startup, durable publication, forced replay and authenticated fork parents.
- [x] 2026-12-30 17:30 UTC. Exercise full replay, invalidation, reorganization and memory tests. Twelve restart tests pass alongside the storage and startup checks. The broader run passed 1,095 tests with 19 ignored.
- [x] 2026-12-30 17:28 UTC. Document the external host memory evidence procedure in runbooks/p2p_node_vps.md.
- [ ] Measure both copies after clean and forced stops and compare height, hash, time and peak memory.
- [x] 2026-12-30 17:10 UTC. Submit HegemonProtocol/hegemon-light-client PR 6 at 21a229a. Service tests pass on offline captures.

## Surprises & Discoveries

The source node in v0.12.5 is unchanged from v0.12.3. The transaction verification pass and ordinary reconstruction both iterate history. The copy contains 17,515 non-genesis blocks. The attached report has no kernel evidence identifying the process responsible for memory exhaustion.

## Decision Log

On 2026-12-30 choose opt-in local trust on Unix. Bind the binary, manifest, ordered raw block records, complete V8 state and reconstructed tip checkpoint. Independently check loaded state, indexes, pending actions and bridge records. Do not reuse private wallet material. The separate service index belongs in the light-client repository.

## Outcomes & Retrospective

Ten initial tests passed, but review found that dropping the prior 512 fork parents could prevent a valid competing announcement above genesis. The corrected path seals those parents and restores them only after authentication. The previous candidate benchmark was stopped during ordinary state reconstruction. Measure only the corrected executable.

## Context and Orientation

node/src/native/storage.rs reads the sled database. node/src/native/node_impl.rs currently performs ordinary reconstruction and a proof pass into temporary state at every open. It publishes verified state under exclusive guards. node/src/native/poseidon2_v8_state.rs defines the typed ledger rows. node/src/native/service.rs starts RPC only after open succeeds. The CLI and native state live in node/src/native/mod.rs.

## Plan of Work

Stream historical records through exact digests and limit both database caches. Add node/src/native/restart.rs to authenticate verified snapshots and advance from trusted publication using verified plans. Keep a validation key outside chain storage. Exercise recovery and measure memory and time. Separately persist only public projections in ops/public-rpc in the light client.

## Concrete Steps

From this checkout run make setup and make node. Run cargo test --locked -p hegemon-node --no-default-features --lib. Copy only native-chain.sled into a private test base and use the matching manifest with explicit loopback P2P, safe loopback RPC, no seeds and no mining. Compare hegemon_latestBlock height and hash after opening following SIGTERM and following SIGKILL on isolated children.

## Validation and Acceptance

Require zero scratch replay on a valid match, full verification when forced or stale, and rejection on unsafe state. Include a newly accepted block before restart. Record time to valid RPC and per-process peak resident memory. Preserve existing consensus verification and protocol identities.

## Idempotence and Recovery

Use fresh test directories. Missing or mismatched evidence routes to full verification. Never reset a real node. An interruption during cache maintenance may cost a full replay.

## Artifacts and Notes

Raw logs and the isolated benchmark driver stay outside source control. Publish no wallet data, local key or chain dump.

## Interfaces and Dependencies

NativeNode::open_with_restart takes config, optional key directory and force-full flag. NativeNode::open retains the original full path. Use BLAKE2 and SHA-512, existing dependency versions and an OS random key. RPC is unchanged.

Initial plan recorded during baseline qualification on 2026-12-30 to separate restart, memory and public-index work.

Updated 2026-12-30 after review to record fork-parent preservation and bounded incremental digest work.

Updated 2026-12-30 to record the corrected build, operator evidence procedure and test outcomes. Startup measurements are being run outside the repository on private chain copies. The external host's failure remains unconfirmed without its event logs.
