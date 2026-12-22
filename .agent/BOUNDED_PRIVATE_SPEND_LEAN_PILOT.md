# Lock the bounded private-spend claims and test their height boundary


Maintain this living plan under `.agent/PLANS.md`. Paths are relative to the repository root.


## Purpose / Big Picture


A reviewer needs to distinguish a changed policy from a rewritten proof. The existing Lean audit lists 17 theorems and prints their axiom dependencies. A new offline check will also record the statements and the model definitions they rely on, then demonstrate which spends the minimum-height rule admits. Run `python3 scripts/bounded_private_spend/check.py --self-test` to see the control cases.


## Progress


- [x] (2026-12-22 19:54Z) Checked the model, its audit, installed Lean and source binding policy. Compiled and replayed the existing module in a temporary directory.
- [x] (2026-12-22 19:58Z) Export elaborated statements and their model definitions, and record their hashes.
- [x] (2026-12-22 19:59Z) Prove both sides of the minimum-height boundary, including a deliberate stricter variant. Test changes to a statement, an indirect definition and a proof.
- [x] (2026-12-22 20:00Z) Document the command, run all controls, and record results.
- [x] (2026-12-22 20:22Z) Replay the five controls and independent kernel checks on official v0.12.4.


## Surprises & Discoveries


The Rust formal-core gate already pins the full Lean source tree and the elaborated types of selected closure theorems. A separate declaration-by-declaration comparison for the 17 policy claims helps reviewers identify changes inside that broader gate. Lean 4.32.2 ships `leanchecker`, which replays declarations in Lean's own kernel. Independent kernel replay requires separate tools outside the pinned distribution.


## Decision Log


On 2026-12-22 Codex chose to put the new files in `scripts/bounded_private_spend/`. Keeping the pinned formal tree intact preserves the existing review and release checks. Rebuild the model in a temporary directory using only the pinned Lean distribution and the source module, since the model imports only Std and Lean's Omega tactic. Compile every altered model successfully before evaluating its effect. An unrelated compilation error cannot count as evidence for an intended outcome.


## Outcomes & Retrospective


The original spend and the stricter variation both compiled and replayed all 17 statements. Only the definition of `BranchSatisfied` changed in the lock. The concrete equality result reversed. The other four variations produced exactly their predicted differences. A separate temporary run rejected a corrupted theorem hash, a changed dependency, a proof that relied on a new axiom, and a missing audit entry. The initial da3923ead3 compatibility run was provisional. Replaying the five compiled controls and both independent kernel controls on v0.12.4 passed. This does not establish native implementation equivalence, cryptographic security or release authorization.


## Context and Orientation


`formal/lean/Hegemon/Policy/BoundedPrivateSpend.lean` defines the branch predicate `BranchSatisfied`, the overall spend condition `Accepted` and the 17 statements in `formal/lean/AuditBoundedPrivateSpend.lean`. An elaborated statement is the expression that Lean checks after resolving notation and implicit arguments. A lock is a reviewed file of SHA-256 digests. It covers a claim's expression and every reachable local model definition, including constructor signatures. A witness is a concrete policy, choice and input with a proof of its expected result.


## Plan of Work


First, add `scripts/bounded_private_spend/Export.lean` and `check.py` to compile a fresh copy, replay its declarations, check axioms and compare the named expressions with `claims.lock.json`. Use structural expression data so proof scripts and source locations do not affect the result. Then add `scripts/bounded_private_spend/Fixture.lean` with a canonical spend and use `Boundary.lean` and `Strict.lean` in that directory for the equality result. The ordinary model must accept at the selected height and reject one earlier. Change the comparison in a temporary copy and require an actual rejection proof at equality. Also change only a proof, change a statement and change a definition reached indirectly. Document limitations and refresh procedures in the adjacent README.


## Concrete Steps


Run these commands from the repository root with Python 3.10 or later and Lean 4.32.2 installed.

    python3 scripts/bounded_private_spend/check.py
    python3 scripts/bounded_private_spend/check.py --self-test

Expect 17 checked claims. Self-test must report each expected result and exit successfully.


## Validation and Acceptance


The default check must reject an unreviewed statement or definition digest and a missing manifest. A proof-only change must preserve all digests. A one-block-early spend must fail, equality must succeed, and a strictly later requirement must flip equality to rejection while all 17 original theorems still compile. The checker must reject missing mutation targets and any unexpected compilation failure.


## Idempotence and Recovery


Normal runs write only to automatically cleaned temporary directories. To review an intentional change, redirect the candidate lock from `python3 scripts/bounded_private_spend/check.py --print-lock` to a separate file and compare with `scripts/bounded_private_spend/claims.lock.json`. Replace the reviewed lock only after understanding the changed declarations. Rerun both commands after resolving a discrepancy.


## Artifacts and Notes


The reviewed declaration digests are stored in `scripts/bounded_private_spend/claims.lock.json`. The audit and model stay untouched. Both the preliminary fixture and v0.12.4 at `590a90a85dd9ce17e547fc1f3f726cc05007cd62` produced the following selected lines.

    PASS 17 claims, 40 dependencies, axiom audit and Lean replay
    PASS original model rejects 9, accepts 10 and 11
    PASS proof only: unchanged
    PASS strict height: dependencies/Hegemon.Policy.BoundedPrivateSpend.BranchSatisfied
    PASS strict model rejects 9 and 10, accepts 11


## Interfaces and Dependencies


The command uses Python's standard library, `lean`, and `leanchecker` for the toolchain named by `formal/lean/lean-toolchain`. The exporter reads a fresh compiled environment and emits JSON. The Python driver hashes canonical records and reports differing declaration names. The script is independent of cargo, node and wallet state.

Initial revision on 2026-12-22 records the design and validation plan before implementation.

Revision on 2026-12-22 records the separate witness modules and the provisional controls. Separate proofs make the changed outcome at equality explicit.

Revision on 2026-12-22 adds the independent replay under scripts/bounded_private_spend/nanoda_replay.py. Build lean4export at 86e4a339507466921dc8c5417c8cb1de1ce7df60 with Lean 4.32.2 and Nanoda at 7aa17cf6d5aca6a298db935f5a317076db2d1e25 with its locked Cargo graph. Run the script with --source formal/lean, --lean, --exporter and --nanoda set to their executable paths and --out set to a fresh directory. Nanoda accepted all 1,645 declarations for the 17 audited roots. It rejected the missing Quot.sound allowance and the altered conservation proof. These checks exercise the original exported proofs, independently of the structural statement locks.

Revision on 2026-12-22 records the v0.12.4 replay. Its export SHA-256 matched 4fbb81217d210fef54053c7f79f5adcce6ed3322a4fa0a2973308b942878c325. No source or export pins changed.
