#!/usr/bin/env python3
"""Offline statement and definition lock for the bounded private-spend model."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
LEAN = HERE.parents[1] / "formal/lean"
MODEL = "Hegemon.Policy.BoundedPrivateSpend"
SOURCE = Path(*MODEL.split(".")).with_suffix(".lean")
AUDIT = Path("AuditBoundedPrivateSpend.lean")
LOCK = HERE / "claims.lock.json"
PIN = "leanprover/lean4:v4.32.2"


def run(cwd, env, *command):
    p = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
    if p.returncode or p.stderr:
        raise ValueError(f"{' '.join(map(str, command))} failed\n{p.stdout}{p.stderr}")
    return p.stdout


def toolchain():
    if (LEAN / "lean-toolchain").read_text().strip() != PIN:
        raise ValueError("Review the policy exporter before changing the Lean pin")
    env = dict(os.environ, ELAN_TOOLCHAIN=PIN, LEAN_NUM_THREADS="2")
    env.pop("LEAN_PATH", None)
    binary = Path(run(LEAN, env, "lean", "--print-prefix").strip()) / "bin"
    env["PATH"] = str(binary) + os.pathsep + env["PATH"]
    version = PIN.split(":v")[1]
    if not run(LEAN, env, "lean", "--version").startswith(f"Lean (version {version},"):
        raise ValueError(f"expected {PIN}")
    if not (binary / "leanchecker").is_file():
        raise ValueError("pinned Lean installation lacks leanchecker")
    return env


def claim_names(audit):
    names = re.findall(r"^#print axioms (\S+)$", audit, re.MULTILINE)
    if len(names) != 17 or len(set(names)) != 17 or not all(
        name.startswith(MODEL + ".") for name in names
    ):
        raise ValueError("expected exactly 17 distinct bounded-policy claims")
    return names


def digest(record):
    encoded = json.dumps(record, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def measure(env, source, audit, witness="Boundary"):
    names = claim_names(audit)
    with tempfile.TemporaryDirectory(prefix="hegemon-policy-") as tmp:
        work = Path(tmp)
        env = dict(env, LEAN_PATH=tmp)
        (work / SOURCE).parent.mkdir(parents=True)
        (work / SOURCE).write_text(source, encoding="utf-8")
        (work / AUDIT).write_text(audit, encoding="utf-8")
        for name in ("Fixture", witness):
            shutil.copyfile(HERE / f"{name}.lean", work / f"{name}.lean")

        def lean(*args):
            return run(work, env, "lean", "-j2", "-DwarningAsError=true", *args)

        for file in (SOURCE, Path("Fixture.lean"), Path(f"{witness}.lean")):
            lean("-o", file.with_suffix(".olean"), file)
        lean(AUDIT)
        # Replay exactly the three freshly compiled modules in Lean's own kernel.
        run(work, env, "leanchecker", MODEL, "Fixture", witness)
        records = json.loads(lean("--run", HERE / "Export.lean", witness, *names))
        if not set(names) <= records.keys():
            raise ValueError("missing theorem records")
        return {
            "format": 1,
            "toolchain": PIN,
            "claims": {n: digest(records[n]) for n in names},
            "dependencies": {n: digest(v) for n, v in records.items() if n not in names},
        }


def differences(before, after):
    if before.keys() != after.keys() or any(
        before[k] != after[k] for k in ("format", "toolchain")
    ):
        raise ValueError("lock schema or toolchain changed")
    changed = set()
    for group in ("claims", "dependencies"):
        a, b = before[group], after[group]
        for name in a.keys() | b.keys():
            if name not in a or name not in b or a[name] != b[name]:
                changed.add(f"{group}/{name}")
    return changed


def self_test(env, source, audit, baseline):
    # Each variant must compile, replay, pass the axiom check and prove the
    # expected concrete spend outcomes. A broken build never counts as a hit.
    cases = [
        (
            "proof only",
            "position rightChoice := rfl",
            "position rightChoice := Eq.trans rfl rfl",
            None,
            "Boundary",
        ),
        (
            "statement",
            "hi0 : input0 < valueBound",
            "hi0 : input0 + 1 < valueBound",
            f"claims/{MODEL}.conservation_from_unchanged_bounded_balance",
            "Boundary",
        ),
        (
            "indirect definition",
            "def zeroHash : HashWords := fun _ => 0",
            "def zeroHash : HashWords := fun _ => 1",
            f"dependencies/{MODEL}.zeroHash",
            "Boundary",
        ),
        (
            "constructor field",
            "branch.hashlock i < 2^32",
            "branch.hashlock i ≤ 2^32",
            f"dependencies/{MODEL}.BranchCanonical.mk",
            "Boundary",
        ),
        (
            "strict height",
            "branch.notBefore ≤ referenceParent",
            "branch.notBefore < referenceParent",
            f"dependencies/{MODEL}.BranchSatisfied",
            "Strict",
        ),
    ]
    for label, old, new, expected, witness in cases:
        if source.count(old) != 1:
            raise ValueError(f"{label}: mutation target missing or ambiguous")
        measured = measure(env, source.replace(old, new), audit, witness)
        changed = differences(baseline, measured)
        if changed != ({expected} if expected else set()):
            raise ValueError(f"{label}: unexpected changed declarations {sorted(changed)}")
        print(f"PASS {label}: {expected or 'unchanged'}")
    print("PASS strict model rejects 9 and 10, accepts 11")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--self-test", action="store_true", help="also compile the five controls")
    mode.add_argument("--print-lock", action="store_true", help="emit a candidate for review")
    opts = parser.parse_args()
    env = toolchain()
    source = (LEAN / SOURCE).read_text(encoding="utf-8")
    audit = (LEAN / AUDIT).read_text(encoding="utf-8")
    baseline = measure(env, source, audit)
    if opts.print_lock:
        print(json.dumps(baseline, indent=2, sort_keys=True))
        return
    changed = differences(json.loads(LOCK.read_text()), baseline)
    if changed:
        raise ValueError("policy lock differs:\n" + "\n".join(sorted(changed)))
    print(f"PASS 17 claims, {len(baseline['dependencies'])} dependencies, axiom audit and Lean replay")
    print("PASS original model rejects 9, accepts 10 and 11")
    if opts.self_test:
        self_test(env, source, audit, baseline)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(f"FAIL: {exc}")
