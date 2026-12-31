# Distribute Hegemon v0.12.6 on the existing network

This plan follows .agent/PLANS.md. The operator requests a public software release on HegemonProtocol/Hegemon. No service, mining, custody, network launch or production authority changes are in scope.

## Progress

- [x] 2026-12-31 UTC. Located the distribution controller at 3c1a9c046c, confirmed live release history and measured the product and retained build evidence.
- [x] Corrected two omitted wallet inventory paths and the local build attribution. Verified all 44 files in private staging.
- [x] Implemented and tested the controller. A fresh offline replay matched the expected evidence digest.
- [x] Staged the 44 files in one private draft. The readback matched every digest.
- [ ] Final independent distribution decision, record promotion and public digest verification.

## Surprises & Discoveries

The product's historical launch route has its own source pins. The prior software release used a separate controller. GitHub cancelled three Apple silicon jobs before acquisition. The native replacement ran locally. The original attempt succeeded on Linux, Intel macOS and Windows. The combined workflow did not pass.

## Decision Log

Use a separate controller for this product only. Bind both the last node and last wallet tags. Preserve the network pins, switch the distribution destination to HegemonProtocol/Hegemon alone, and check the exact mixed set of builds. Never use an unverified substitute, another job attempt or an automatic latest artifact. Keep logs and disposable payment records private.

## Context and Orientation

The product at 926bb983aca966fb8704523c9e23b520b677c03b is separate from this controller. The read-only build controller at 3a927f749d95044a9f3f14548d96a02f8a1a9f4b produced the hosted evidence on run 52850164098. The distribution process follows docs/releases/MAINTENANCE.md. Check the source in a clean full-history checkout. Use Python 3, Git, the GitHub CLI and Rust 1.91.1 for the private evidence replay.

## Plan of Work and Concrete Steps

Run python3 -IB scripts/check_maintenance_126.py --source ../verify and the three tests listed in docs/releases/V0.12.6-review.md from the distribution checkout. The source checker validates the full change and build inventory. The offline build verifier consumes the private work directory and checks the separate payment records. Run python3 -IB scripts/publish_maintenance_126.py --stage .. --source ../verify with the original evidence. Check the single proposed record before adding config/maintenance/v0.12.6.json. The publication workflow verifies the exact source, draft and digests again. Verify the public result with python3 -IB scripts/publish_maintenance_126.py --verify.

## Validation and Acceptance

Require unchanged proof, network, lock and consensus inputs, exact approved file identities, each native launcher, genesis and proof check, and independently replayed payments. A mismatched build, report, source, tag, draft or digest must fail. Success means all 44 verified files and the tag resolving to the product commit.

## Idempotence and Recovery

Resume matching partial drafts only. Never replace an existing tag. A failed promotion leaves the draft for diagnosis. Retry a failed read without repeating a publication.

## Outcomes & Retrospective

This plan records the process on the controller branch. It does not alter any of the four products or authorize a deployment.
