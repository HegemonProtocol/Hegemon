# Keep peer-cache errors from disabling native P2P

This ExecPlan follows .agent/PLANS.md. The initial source is HegemonProtocol/Hegemon main at bc5864c5c1b286fa613f6aeb7dce6d0e114eca24. The follow-up is separate from the open PRs.

## Purpose

The peer-address file is a cache of authenticated outbound successes, not consensus state. A failed write must not terminate networking. A truly failed P2P or sync service must not leave the process apparently healthy, or keep mining and serving independently indefinitely.

## Progress

- [x] (2026-12-29 21:11 UTC) Verified the canonical repository and base, reviewed cache callers and native service lifecycle.
- [x] Implemented best-effort cache persistence with one dirty snapshot, bounded retry interval, and heartbeat retry; retained filtering, authentication, TTL, capacity, wire format and atomic temporary-file replacement semantics.
- [x] Supervise P2P, sync and gossip tasks; clear peer observers on P2P drop, mark failed HTTP health, stop mining and propagate unexpected task exit.
- [x] Added deterministic cache write/recovery and startup/filtering regressions, authenticated loopback gossip regression, observer cleanup, actual occupied-listener lifecycle test and HTTP policy checks. Final complete network suite passed 168 tests, including the expanded authenticated callback case.
- [x] Release build passed; final node library suite passed 1,096 tests with 19 existing ignored and zero failures; final network suite passed all 168.
- [x] Actual isolated SMZL binary: occupied P2P bind exits 1 and RPC is unavailable; healthy start returns HTTP 200 at height zero and SIGTERM exits 0.
- [x] Lean 4.32.2 checked the unchanged peer-store capacity and RPC-admission modules, generated both sets of vectors, and both Rust conformance tests passed using those vectors. 14 governance tests passed; claims checker passed. Full Lean qualification not run.
- [x] Exact source claims and blueprint checkers passed: 122 claims/nodes, 271 implementation bindings, 122 pending external reviews. 82 changed source bindings refreshed with governance receipts; semantic diff confirms no other metadata change.
- [x] Verified the staged source/config tree matches the independently constructed GitHub tree before adding this plan; final PR publication follows.

## Surprises & Discoveries

The cache can fail during startup filtering, normal outbound admission/disconnect, authenticated listener callbacks or heartbeat cleanup. The old code propagated each failure out of the P2P loop. Native service startup detached the task and only logged its failure, so the independent RPC server could remain running. Health returned a constant successful response. A failed cache write must not be equated with failed canonical state storage.

## Decision Log

The peer cache's public Rust methods now explicitly return their in-memory result rather than a persistence result. All in-tree callers were updated. Persistence errors are logged and the latest state is retried after a 30-second cooldown, not queued. No persisted record schema or admission filter changes. The normal healthy HTTP response is preserved; real critical task failures return 503 with ok false during termination. The node fail-stops rather than reconstructing only part of a live network service; ordinary disconnects and zero peer count remain nonfatal. No Lean theorem, consensus rule, cryptographic path, release authorization or source freeze policy changes.

## Outcomes & Retrospective

The network and node tests establish the scoped implementation behavior, not universal liveness guarantees. The source-policy receipt and CI source digests are mechanically refreshed using the repository checker after the 14 governance tests, without changing claim content, review statuses or authority. All 122 external reviews remain pending. The frozen-source release gate is not changed. Global cargo fmt reports pre-existing issues in 20 untouched files; targeted rustfmt checks and git diff --check pass. Full release/Lean qualification and independent review remain separate.

## Context and validation

network/src/peer_store.rs maintains the advisory cache and retry state. network/src/service.rs invokes retry on its existing heartbeat and clears observers when the service is dropped. node/src/native/service.rs owns the critical task set during RPC serving; node/src/native/rpc.rs uses the same failure-aware health payload in Safe and PublicSubmit.

From the repository root with rust-toolchain.toml's Rust 1.91.1, run cargo test --locked --release -p network, make node, and cargo test --locked --release -p hegemon-node --lib. Run the focused occupied P2P listener and public/safe HTTP health tests. All networking tests use in-process or loopback fixtures only; no live mainnet contact. Validate the release binary with disposable isolated loopback configuration and observe failure exit with an occupied P2P listener and normal health while running. Run the pinned governance tests and source-binding checker without changing external review or release authority. Report checks not run rather than claiming full Lean or source-freeze qualification.
