# Reuse exact private-spend proof verification during pending admission

## Purpose

Each pending private-spend admission currently rebuilds its candidate batch and verifies every accumulated proof. At one parent, twenty independent valid payments submitted sequentially can cause 210 cryptographic calls. Keep the existing state validation and consensus semantics, but reuse a successful expensive proof verdict for byte-identical input under the same source and canonical parent.

## Progress

- [x] (2026-12-26) Trace local and peer ingress, work-template preparation, the exact launch verifier, and canonical replay. Confirm the pending-batch connector is shared by preflight and work preparation.
- [x] (2026-12-26) Add scoped bounded memory cache and explicit pending-batch connector. Add unit regressions and genuine-spend lifecycle assertions. Document the boundary in DESIGN.md and METHODS.md.
- [x] (2026-12-27) Build and run focused and broader node tests. First release build found the new parking_lot mutex made the existing proof-window panic boundary non-UnwindSafe; replaced it with a standard poison-aware mutex that falls back to fresh verification, and added a regression. The retry built the no-default-features release node. The four focused cache tests passed, and the genuine restored-wallet spend lifecycle passed in 79.40 seconds, including warm/cold equivalence, duplicate/nullifier and changed-proof rejection. The broader development-feature suite completed with 1,105 passed, six failed and 25 ignored. An identical unmodified-main run at bc5864c5 had 1,101 passed, the exact same six failures with identical errors, and the same 25 ignored. All existing test outcomes matched; only the four new passing tests differed.
- [x] (2026-12-27) Review diff and check formal source-binding and node release qualification status without changing approval policy.
- [ ] Publish the reviewed branch and open a separate PR.

## Surprises and discoveries

The pending-batch path also verifies the current template periodically. The existing default launch connector is used for canonical import and replay, so an explicit opt-in connector avoids changing either. The repository's first-run setup needs privileged package installation; this environment has no sudo. Install the checked-in pinned Rust version into a writable local toolchain directory and try the normal release build, without changing the repository toolchain or dependency lock.

## Decision log

Use the entire exact native carrier rather than a public statement digest or action ID. The hash set performs full byte equality, so a hash collision cannot produce a cache hit. Key the retained scope by source chain, manifest, genesis, private-spend relation, parent height and hash; candidate hash is deliberately excluded because adding actions changes it, and the cryptographic verifier consumes only the exact statement and proof. All reference validation and effect construction remains outside the cache. The native state planner still checks ordered effects and nullifiers. Keep the cache process-local and do not reuse canonical proof results, failures or stored receipts. Bound allocations to the existing block-action budget and proof count; eviction only affects performance. Parallel duplicate misses may verify twice; never execute cryptography while holding the lock.

## Plan of work

In node/src/native/launch_v8_verifier.rs, add the cache and opt-in NativeLaunchVerifier constructor method. In native_proof_binding.rs expose a pending-batch connector; in mod.rs and node_impl.rs own one cache per NativeNode and use it only in verify_poseidon2_v8_action_batch_against_parent. The canonical default connector must initialize no cache. In solo_payout_rotation_lifecycle.rs check the genuine proof before and after repeated preflight and template building.

## Validation and acceptance

From repository root use make node and cargo test --locked --release -p hegemon-node --lib pending_private_spend_cache. The call-count test should report twenty expensive callback invocations rather than 210, while changed bytes, unsuccessful proof, parent/source changes and eviction require verification. Run the node library tests and the funded development lifecycle test described in METHODS.md. The latter must still admit and mine a genuine proof and recover the recipient notes, with exactly one pending cryptographic call across repeated preflight and work construction. A source review must confirm no cache appears on canonical import/replay connectors. The release gate and formal review binding policy remain strict; if source qualification requires independent approval, record it rather than resetting review claims or bypassing checks.

## Outcomes and retrospective

The real funded-spend path and focused cache regression suite passed; the four callback tests are not a wall-clock benchmark. Broad test comparison established no changed outcome across the 1,132 existing tests. All 14 formal governance unit tests passed. The strict source gate and source-bound governance digest check correctly reject changed node sources; independent node baseline qualification and review remain separate. This is a node-side throughput improvement, not a protocol upgrade, a formal proof of performance, or a change to consensus.
