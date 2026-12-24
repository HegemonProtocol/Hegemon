# Bound encrypted snapshot work in private-spend catch-up

This living plan follows .agent/PLANS.md.

## Purpose and context

A recovering wallet downloads bounded pages of canonical blocks. Its local mirror
is the history needed for balances, spending and fork recovery. Rewriting that
entire history per page makes a full scan increasingly expensive. A user should
be able to interrupt the CLI and resume from a complete encrypted prefix, with
all pending reservations and discovered addresses consistent with that prefix.

## Progress

- [x] (2026-12-24 03:10Z) Compared Pauli-Group/Hegemon#225 with HegemonProtocol/Hegemon main at bc5864c5.
- [x] (2026-12-24 03:13Z) Adapt the owning replay to checked source pages, CLI send, status and waits.
- [x] (2026-12-24 03:21Z) Test current source pages, publication failures, interrupted recovery and wallet compatibility.

## Surprises & Discoveries

The new repository already performs one common-ancestor rollback and one undo
copy and encrypted write per source page. Pages can contain a single block.
It has a separate validation cache that may only certify a published image.

## Decision Log

On 2026-12-23 (Toronto), retain the v0.12.5 authority, worker, page limits
and validation cache. Port the owning replay from the earlier PR. The CLI can
move its sole writer into a handle with no spending interface. Failed operations
discard it. This permits in-place replay without per-page undo copies. At a
page boundary save after max(32, floor(saved height / 256)) new blocks, except
that the last page waits for the final network check. Keep ordinary page calls
and the all-or-genesis creation scan separate.

## Plan of Work and interfaces

In wallet/src/store/private_spend_replay.rs add PrivateSpendReplay. In
wallet/src/store.rs let only this owned operation defer publication. Continue
checking birthday and payout metadata. In wallet/src/bin/private_spend.rs and
its send.rs move the writer through each sync. Publish the final suffix before
issuing a validation tag or returning a usable writer. No new dependencies.

## Concrete steps and validation

From the repository root use disposable temporary wallets and run

    cargo test --locked --release -p wallet --lib private_spend_replay
    cargo test --locked --release -p wallet --bin private-spend
    cargo test --locked --release -p wallet --test private_spend_app
    cargo check --locked -p wallet --bin private-spend --features private-spend-dev-artifacts

Check that a partial suffix stays invisible on disk, a failed operation cannot
yield a writer, and a verified final tip, change and reservations survive reopen.
Compare published encrypted bytes with immediate page writes on identical input.

## Idempotence and recovery

Tests create isolated temporary files. Retry from the last complete file after
an interruption. A failed rename or directory sync requires reopening. Keep
the original backup and never automatically retry a payment.

## Outcomes & Retrospective

Eight replay regressions, 28 CLI unit tests and four app tests passed. The
development feature check and node build passed. On 64 synthetic blocks in
four-block pages with one wallet reward the direct path published 211,408
encrypted bytes in 16 saves. Catch-up published 34,098 bytes in two saves.
A rejected final hash left height 32 on disk and replay to 64 recovered the
same balance and tip as direct application. Counts exclude initialization,
cache tags and filesystem metadata. They do not predict mainnet latency.

Initial revision records the new repository and why a direct cherry-pick would regress page processing.
