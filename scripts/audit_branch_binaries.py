#!/usr/bin/env python3
"""Check the four native products in branch CI. This command never issues a release receipt."""
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_release_crypto_profile as profile

MANIFEST = "target/release/hegemon-release-artifacts.json"
DISTRIBUTION_REFUSAL = (b"v0.12 private launch authorization failed: "
                        b"SMZL release check failed. release control mismatch .github/workflows/ntime-rolling.yml\n")


def check_context(args, env):
    if args:
        raise ValueError("branch binary audit takes no arguments")
    ref = env.get("GITHUB_REF", "")
    if (env.get("GITHUB_REF_TYPE", "branch") != "branch"
            or env.get("GITHUB_EVENT_NAME", "") not in ("", "push", "pull_request", "workflow_dispatch")
            or (ref or env.get("GITHUB_ACTIONS")) and not ref.startswith(("refs/heads/", "refs/pull/"))):
        raise ValueError("branch binary audit requires a branch or pull request")


def check_sweeps(binaries):
    # The shell audit treats absent files as warnings outside distribution and
    # searches pipelines for matches. Independently require a working scanner.
    command = ["bash", "scripts/security-audit.sh"]
    for i, binary in enumerate(binaries):
        output = subprocess.run(["strings", str(binary)], cwd=ROOT, stdout=subprocess.PIPE,
                                check=True, timeout=120).stdout
        if profile.PROFILE_MARKER.encode() not in output:
            raise ValueError(f"strings did not report the compiled marker in {binary.name}")
        command.extend(["--node-bin" if i == 0 else "--binary", str(binary)])

    result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, timeout=900)
    print(result.stdout, end="")
    result.check_returncode()
    lines = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout).splitlines()
    scans = [(line, lines[i + 1]) for i, line in enumerate(lines[:-1]) if line.startswith("Checking: ")]
    if scans != [(f"Checking: {binary}", "✅ No forbidden ECC symbols") for binary in binaries]:
        raise ValueError("incomplete symbol scan")
    # The pinned audit has 23 source checks and 18 Cargo.lock checks.
    checks = [line for line in lines if line.startswith("Checking for '")]
    if (sum(line.endswith("... ✅ Clean") for line in checks) < 23 or
            sum(line.endswith("in Cargo.lock... ✅ Not present") for line in checks) < 18):
        raise ValueError("incomplete source or dependency scan")
    for check in ("No Plonky3 runtime dependency", "Approved primitives found:", "AUDIT PASSED"):
        if check not in result.stdout:
            raise ValueError("missing audit result for " + check)


def check_distribution_refusal():
    # Independent negative control. A new release decision or a different
    # failure must stop this branch-only lane for review.
    result = subprocess.run([sys.executable, "-I", "-B", "scripts/check_release_crypto_profile.py",
                             "--manifest", MANIFEST, "--require-executed", "--smzl-distribution"],
                            cwd=ROOT, capture_output=True, timeout=2700)
    if (result.returncode, result.stdout, result.stderr) != (1, b"", DISTRIBUTION_REFUSAL):
        raise ValueError(f"unexpected distribution result ({result.returncode}): {result.stderr!r}")
    print("Confirmed distribution refusal.", result.stderr.decode().strip())


def audit():
    if not profile.v012_selected(ROOT):
        raise ValueError("expected v0.12 source")
    manifest = ROOT / MANIFEST
    # This also checks the source identity, lock, host target, native formats,
    # ordered product names and paths, file digests and distribution controls.
    before = profile.private_launch_snapshot(ROOT, manifest)
    binaries = before[2]
    gate = subprocess.run([sys.executable, "-I", "-B", "scripts/check_smallwood_v5_candidate_gate.py",
                           "--root", str(ROOT)], cwd=ROOT, check=True, timeout=120,
                          stdout=subprocess.PIPE, text=True)
    if not gate.stdout.endswith(" posture=inactive\n"):
        raise ValueError("expected inactive candidate gate")
    print(gate.stdout, end="")
    check_sweeps(binaries)
    for binary, (_, name) in zip(binaries, profile.PRIVATE_LAUNCH_ARTIFACTS, strict=True):
        profile.validate_binary_profile_markers(binary, name)
        # As in the v0.12 launch checker, only the exact legacy refusal is valid.
        if profile.run_profile(binary, name, allow_unapproved_profile=True) is not None:
            raise ValueError(f"{name} unexpectedly accepted the legacy production profile")
    check_distribution_refusal()
    if not profile.v012_selected(ROOT) or profile.private_launch_snapshot(ROOT, manifest) != before:
        raise ValueError("source, manifest, products or release controls changed during branch audit")
    print("Branch CI verified four native products and four legacy profile refusals. "
          "Production and distribution remain unauthorized.")


if __name__ == "__main__":
    try:
        check_context(sys.argv[1:], os.environ)
        audit()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Branch binary audit failed. {exc}")
