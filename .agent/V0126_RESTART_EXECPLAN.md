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
- [x] 2026-12-30 19:38 UTC. Clean recovery took 4,437.058 seconds on the released node and 89.121 seconds on the standalone candidate. The standalone candidate recovered after a kill in 83.943 seconds.
- [x] 2026-12-30 21:23 UTC. Complete the released crash test and compare the integrated build on a fresh copy of the same snapshot. All processes returned the same tip.
- [x] 2026-12-30 19:41 UTC. Create a new local integration branch from main bc5864c, retaining the heads of #3, #4, #7, #5, #6, #8 and standalone 6365cc9.
- [x] 2026-12-30 19:50 UTC. Reconcile disk-backed scratch storage, health responses, wallet publication failures, historical sync behavior and source evidence.
- [x] 2026-12-30 20:14 UTC. Verify combined node, wallet, service and source checks. The 122-block disposable real-spend lifecycle passed, including a pending payment over forced replay and authenticated restarts. The full node suite passed 1,119 with 19 ignored, network passed 153, wallet and CLI passed 422 with eight ignored, and walletd passed 19.
- [x] Reconfirm that the integrated executable being measured is byte-identical to the final locked node build. Keep the previous release authority untouched.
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

## Combined qualification

The new request on 2026-12-30 includes William’s changes. Use .agent/DISK_BACKED_STARTUP_REPLAY_EXECPLAN.md, .agent/P2P_CACHE_FAILURE_EXECPLAN.md, .agent/PENDING_PRIVATE_SPEND_PROOF_CACHE_EXECPLAN.md and .agent/wallet-recovery-checkpoints/SHARED.md. Preserve his commits locally. Adapt the older #224 transfer window to the current recovery path. #225 was ported as #3. Keep explicit expiry handling because #219 would silently free potentially submitted payments. Avoid changes to consensus or release approval.

Test unconfirmed payment checks, automatic reopen refusal for ambiguous wallet writes, RPC health and full transfer pages on a verified recovery target. Run cargo build --release --locked -p hegemon-node --bin hegemon-node --no-default-features, then the node library, wallet and peer-cache suites and the source checks. Use the disk-backed scratch store under the data volume, then a clean restart and crash recovery after validating the same fixed tip. Preserve the first candidate for comparison.

Adaptation notes for the 2026-12-30 combined build. HegemonProtocol/Hegemon #3 includes Pauli-Group/Hegemon #225. The 64-block transfer-page scheduling and regression are adapted from William Doyle’s Pauli-Group/Hegemon #224 at 25d550659eaf521df19ae3d03d1a1fa1a8bb0549. The trusted on-disk wallet generation is never inferred from a failed final sync. The measured executable uses the same manifest, identity and proof fixture as the prior node. Old exact source inventories cannot authorize a modified binary. Retain the unmodified CI and authorization checks.

## Final local results

On 2026-12-30, the integrated 0.12.6-rc.2 source at 9d4d482 and the released v0.12.3 node both served the same 17,515-block history. The control took 4,437.058 seconds after SIGTERM and 5,338.587 after SIGKILL. The integrated candidate took 59.545 and 60.266 seconds respectively. Peak resident memory in MiB was 5,631 and 6,658 on the control versus 4,631 and 4,638 on the candidate. Full verification took 5,383.330 and 5,471.114 seconds respectively. These are single observations with shared workloads on macOS. They do not establish the cause of an external server outage.

Both integrated restarts matched authenticated evidence and skipped scratch replay. The first pass used a new directory on the node data volume and removed it. Independent release review is outstanding. The clean full-history source check correctly rejects the changed verifier and historical controls. No publication or deployment is part of this run.

Updated after all test children exited to preserve the actual paired measurements and release limits.

## v0.12.6 integration and native qualification

On 2026-12-30 the operator authorized merging #3 through #8 with the
combined corrections and building all four native targets. Preserve
their original ancestry in one integration merge. Change the four
product labels together and keep the pinned 0.12.3 network identity.
Apply rustfmt 1.91.1 to the touched state module and refresh the three
formal inventories. Validate the exact delta against main at bc5864c.
Retain the frozen source and independent authorization checks.

Run the branch checks with full history and verify the launcher, package
and version tests. Bind the read-only build workflow to a clean commit
and tree. Require locked native builds for Linux x86-64, Windows x86-64,
Apple silicon and Intel Mac, packaged isolated genesis, the retained
positive and negative proof corpus, recovery and networking tests and
disposable development payments with fresh replay. Preserve platform
receipts separately. Reject any mismatch or incomplete run. This stage
does not grant source or platform approval, tag, publish or deploy.
