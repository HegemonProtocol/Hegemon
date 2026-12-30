"""Offline branch audit controls. Use disposable files and simulate external tools."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_branch_binaries as audit
import test_v012_crypto_profile as fixtures


class BranchAudit(unittest.TestCase):
    def setUp(self):
        self.f = f = fixtures.Selection()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.paths = [str(f.root / row["path"]) for row in f.rows]
        self.gate = "SmallWood V5 candidate gate passed: profile=test posture=inactive\n"
        self.sweep = (
            "Checking for 'pattern'... ✅ Clean\n" * 23
            + "Checking for 'crate' in Cargo.lock... ✅ Not present\n" * 18
            + "".join(f"Checking: {p}\n\033[0;32m✅ No forbidden ECC symbols\033[0m\n"
                      for p in self.paths)
            + "No Plonky3 runtime dependency\nApproved primitives found: 5/5\nAUDIT PASSED\n"
        )
        self.denial = (1, b"", b"v0.12 private launch authorization failed: "
                       b"SMZL release check failed. release control mismatch .github/workflows/ntime-rolling.yml\n")
        self.strings = audit.profile.PROFILE_MARKER.encode()
        self.scan_code = 0

    def simulate(self, cmd, **kwargs):
        f = self.f
        if cmd[0] == "strings":
            self.assertTrue(kwargs["check"])
            self.assertIn(cmd[1], self.paths)
            f.steps.append("strings:" + Path(cmd[1]).name)
            return subprocess.CompletedProcess(cmd, 0, self.strings)
        if cmd[0] == "bash":
            self.assertEqual(cmd, ["bash", "scripts/security-audit.sh", "--node-bin", self.paths[0],
                                   "--binary", self.paths[1], "--binary", self.paths[2],
                                   "--binary", self.paths[3]])
            f.steps.append("scan")
            return subprocess.CompletedProcess(cmd, self.scan_code, self.sweep)
        if cmd[0] == sys.executable and cmd[3].startswith("scripts/"):
            self.assertEqual(kwargs["cwd"], f.root)
            self.assertEqual(cmd[1:3], ["-I", "-B"])
            if cmd[3] == "scripts/check_smallwood_v5_candidate_gate.py":
                self.assertEqual(cmd[4:], ["--root", str(f.root)])
                self.assertTrue(kwargs["check"])
                f.steps.append("gate")
                return subprocess.CompletedProcess(cmd, 0, self.gate)
            self.assertEqual(cmd[3:], ["scripts/check_release_crypto_profile.py", "--manifest",
                                       "target/release/hegemon-release-artifacts.json",
                                       "--require-executed", "--smzl-distribution"])
            f.steps.append("distribution")
            f.after_authorizer()
            return subprocess.CompletedProcess(cmd, *self.denial)
        return f.simulate(cmd, **kwargs)

    def exercise(self):
        with patch.object(audit, "ROOT", self.f.root), \
             patch.object(audit.profile, "rustc_host", return_value=self.f.target), \
             patch.object(subprocess, "run", side_effect=self.simulate), redirect_stdout(io.StringIO()):
            audit.audit()

    def test_context(self):
        audit.check_context([], {"GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "push"})
        audit.check_context([], {"GITHUB_REF": "refs/pull/1/merge", "GITHUB_EVENT_NAME": "pull_request"})
        for env in ({"GITHUB_REF": "refs/tags/v0.12.3"}, {"GITHUB_REF_TYPE": "tag"},
                    {"GITHUB_EVENT_NAME": "release"}, {"GITHUB_ACTIONS": "true"}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                audit.check_context([], env)
        with self.assertRaises(ValueError):
            audit.check_context(["--allow-unapproved-profile"], {})

    def test_order_and_coverage(self):
        self.exercise()
        products = ["hegemon-node", "wallet", "walletd", "private-spend"]
        self.assertEqual(self.f.steps, ["verify", "gate", *("strings:" + p for p in products),
                                       "scan", *products, "distribution", "verify"])

    def test_manifest_before_products(self):
        self.f.verify_code = 1
        with self.assertRaisesRegex(SystemExit, "manifest verification failed"):
            self.exercise()
        self.assertEqual(self.f.steps, ["verify"])

    def test_candidate_gate(self):
        self.gate = self.gate.replace("inactive", "authorized")
        with self.assertRaisesRegex(ValueError, "inactive"):
            self.exercise()

    def test_absent_or_incomplete_scan(self):
        original = self.sweep
        for token in ("No forbidden ECC symbols", "Clean", "Not present",
                      "No Plonky3 runtime dependency", "Approved primitives found:", "AUDIT PASSED"):
            self.sweep = original.replace(token, "omitted", 1)
            with self.subTest(token=token), self.assertRaises(ValueError):
                self.exercise()
        self.sweep = original
        self.scan_code = 1
        with self.assertRaises(subprocess.CalledProcessError):
            self.exercise()
        self.strings = b""
        with self.assertRaisesRegex(ValueError, "strings"):
            self.exercise()

    def test_malformed_marker_even_with_matching_digest(self):
        binary = Path(self.paths[-1])
        binary.write_bytes(binary.read_bytes() + b"HEGEMON_PRODUCTION_CRYPTO_PROFILE:invalid")
        self.f.rows[-1]["sha256"] = audit.profile.sha256_file(binary)
        self.f.manifest.write_text(json.dumps(dict(target_triple=self.f.target, artifacts=self.f.rows)))
        with self.assertRaisesRegex(SystemExit, "malformed compiled"):
            self.exercise()

    def test_legacy_refusals_only(self):
        self.f.refusal += " extra"
        with self.assertRaisesRegex(SystemExit, "profile command failed"):
            self.exercise()
        with patch.object(audit.profile, "run_profile", return_value={}), \
             self.assertRaisesRegex(ValueError, "unexpectedly accepted"):
            self.exercise()

    def test_distribution_must_refuse_exactly(self):
        error = self.denial[2]
        old = error.replace(b".github/workflows/ntime-rolling.yml", b"DESIGN.md")
        for result in ((1, b"", old), (0, b"{}", b""), (0, b"", error), (2, b"", error), (1, b"{}", error),
                       (1, b"", b"unrelated error\n"), (1, b"", error + b"extra\n")):
            self.denial = result
            with self.subTest(result=result), self.assertRaisesRegex(ValueError, "distribution result"):
                self.exercise()

    def test_after_distribution(self):
        self.f.after_authorizer = lambda: self.f.checker.write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed during"):
            self.exercise()
        self.f.after_authorizer = lambda: Path(self.paths[1]).write_bytes(b"changed")
        with self.assertRaisesRegex(SystemExit, "digest differs"):
            self.exercise()


if __name__ == "__main__":
    unittest.main()
