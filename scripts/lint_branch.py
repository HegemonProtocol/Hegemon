#!/usr/bin/env python3
"""Lint current sources using the frozen node's formatting policy. No release authority."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
NODE = "da3923ead3a1496654495909ddb0b590c12aa4e3"
CLIPPY = (
    "hegemon-node protocol-kernel protocol-shielded-pool wallet network consensus "
    "consensus-light-client synthetic-crypto transaction-circuit block-circuit cashvm-bridge",
    "superneo-backend-lattice superneo-hegemon superneo-bench native-backend-ref native-backend-timing",
)


def check(script, *args, cwd=ROOT):
    print(f"Checking {script} {' '.join(args)} in {cwd}", flush=True)
    subprocess.run([sys.executable, "-I", "-B", f"scripts/{script}.py", *args],
                   cwd=cwd, check=True, stdin=subprocess.DEVNULL)


def formatting(node):
    # policy() authenticates the historical node and disables postimage exemptions.
    # Run rustfmt and validate its reported files exclusively in the live checkout.
    gate = runpy.run_path(str(node / "scripts/check_ntime_candidate_formatting.py"))
    gate["git"](ROOT, "merge-base", "--is-ancestor", gate["BASELINE_COMMIT"], "HEAD")
    policy = gate["policy"]
    old, inherited = policy(node)
    fmt = ["cargo", "+1.91.1", "fmt"]
    options = dict(cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    version = subprocess.run([*fmt, "--version"], timeout=60, check=True, **options)
    old.require(not version.stderr and version.stdout.strip() == old.RUSTFMT_VERSION,
                "pinned rustfmt differs")
    for name in ("workspace", "htlc", "proof-backend"):
        path = old.MANIFESTS[name]
        manifest = ["--manifest-path", path] if path else []
        result = subprocess.run([*fmt, *manifest, "--all", "--", "--check", "--color", "never"],
                                timeout=180, **options)
        failures = old.parse_failure(ROOT, result.returncode, result.stdout, result.stderr)
        old.verify_failures(ROOT, failures, inherited)
        print(f"Branch formatting {name} passed with {len(failures)} unchanged debt files", flush=True)
    old.require(policy(node)[1] == inherited, "formatting baseline changed during validation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    node = parser.parse_args().node.resolve(strict=True)
    os.environ.update(GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")
    git = ["git", "-C", str(node)]
    if (subprocess.check_output([*git, "rev-parse", "HEAD"]).strip() != NODE.encode()
            or subprocess.check_output([*git, "status", "--porcelain", "--untracked-files=all"])):
        raise SystemExit("Expected the clean v0.12.3 node checkout")
    for name in ("scripts/test_check_qualified_formatting.py", "scripts/check_qualified_formatting.py",
                 "scripts/check_ntime_candidate_formatting.py", "config/qualified-formatting-baseline.json"):
        if (ROOT / name).is_symlink() or (ROOT / name).read_bytes() != (node / name).read_bytes():
            raise SystemExit(f"Branch formatting control differs from node checkout: {name}")
    check("test_check_qualified_formatting", cwd=node)
    check("test_check_qualified_clippy")
    check("test_check_ntime_candidate_formatting")
    formatting(node)
    check("check_native_startup_policy")
    check("check_smallwood_v5_candidate_gate")
    for packages in CLIPPY:
        args = [arg for name in packages.split() for arg in ("-p", name)]
        check("check_qualified_clippy", *args, "--all-targets")


if __name__ == "__main__":
    main()
