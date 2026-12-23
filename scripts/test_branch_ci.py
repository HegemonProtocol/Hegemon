"""Regression tests for main CI routing, command coverage and fail-closed controls."""
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import branch_ci as ci
import lint_branch


class BranchCI(unittest.TestCase):
    def test_only_ordinary_main_events(self):
        push = dict(GITHUB_REF_TYPE="branch", GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="push")
        pr = dict(push, GITHUB_REF="refs/pull/2/merge", GITHUB_EVENT_NAME="pull_request",
                  GITHUB_HEAD_REF="fix/checks", GITHUB_BASE_REF="main")
        self.assertFalse(ci.candidate_pr(push))
        self.assertFalse(ci.candidate_pr(pr))
        for env in (dict(push, GITHUB_REF_TYPE="tag"), dict(push, GITHUB_REF="refs/tags/v0.12.3"),
                    dict(push, GITHUB_EVENT_NAME="workflow_dispatch"),
                    dict(push, GITHUB_REF="refs/heads/codex/combined-test"),
                    dict(pr, GITHUB_BASE_REF="candidate"), {"GITHUB_ACTIONS": "true"}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                ci.candidate_pr(env)

    def test_candidate_merge_uses_original_commands(self):
        for head in ("codex/combined-test", "codex/v0.11.5-test"):
            env = dict(GITHUB_REF_TYPE="branch", GITHUB_REF="refs/pull/123/merge",
                       GITHUB_EVENT_NAME="pull_request", GITHUB_BASE_REF="main", GITHUB_HEAD_REF=head)
            self.assertTrue(ci.candidate_pr(env))
            for command in ("lint", "audit", *("test-" + s for s in ci.SHARDS)):
                with self.subTest(head=head, command=command), patch.object(ci, "run") as run, \
                     patch.dict(ci.os.environ, env), patch.object(sys, "argv", ["branch_ci.py", command]):
                    ci.main()
                    expected = ci.AUDIT.split() if command == "audit" else ["./scripts/check-core.sh", command]
                    run.assert_called_once_with(*expected)

    def test_exact_candidate_and_main_jobs(self):
        strict = ci.CANDIDATE.read_text()
        self.assertEqual(strict.replace(ci.STRICT, ci.ORIGINAL, 1).encode(),
                         ci.git("show", ci.NODE + ":.github/workflows/ci.yml"))
        branch = ci.render(strict)
        self.assertEqual(branch.encode(), ci.BRANCH.read_bytes())
        self.assertEqual(branch.count(ci.DRIVER) - 1, 3)  # exclude regeneration comment
        self.assertIn("run: " + ci.DRIVER + "audit\n", branch)
        self.assertIn("run: " + ci.DRIVER + "lint\n", branch)
        self.assertIn("run: " + ci.DRIVER + '"test-${{ matrix.shard }}"\n', branch)
        for token in ("--require-binary", "codex/combined-*", "codex/v0.11.5-*", "workflow_dispatch:",
                      "native-backend-security", "test-\u0024{{ matrix.shard }}", "release-binaries",
                      'test "$RELEASE_BINARIES_RESULT" = success'):
            with self.subTest(token=token), self.assertRaises(ValueError):
                ci.render(strict.replace(token, "removed", 1))

    def test_live_shards(self):
        for shard in ci.SHARDS[1:]:
            with self.subTest(shard=shard), patch.object(ci, "run") as run, \
                 patch.object(sys, "argv", ["branch_ci.py", "test-" + shard]):
                ci.main()
                run.assert_called_once_with("./scripts/check-core.sh", "test-" + shard)

    def test_base_commands_and_checkout_split(self):
        core = (ci.ROOT / "scripts/check-core.sh").read_text().split("run_test_base() {")[1].split("\n}")[0]
        branch = (ci.ROOT / "scripts/test-branch-base.sh").read_text()
        frozen, live = branch.split("\n)\n")
        def commands(text):
            cmds = re.findall(r"^ *(?:python3 |cargo test |CARGO_TARGET_DIR=).*$",
                              text.replace("\\\n", "").replace("\n  ", "\n"), re.M)
            return [" ".join(cmd.split()) for cmd in cmds]
        self.assertCountEqual(commands(core) + ["python3 -I -B scripts/check_v012_inherited.py"],
                              commands(branch))
        self.assertEqual(len(commands(frozen)), 4)
        self.assertEqual(live[live.index("cargo test"):].strip(), re.sub(
            r"^  ", "", core[core.index("cargo test"):], flags=re.M).strip())

    def test_both_clippy_invocations(self):
        core = (ci.ROOT / "scripts/check-core.sh").read_text().replace("\\\n", "")
        commands = re.findall(r"scripts/check_qualified_clippy.py (.*)--all-targets", core)
        self.assertEqual([[p for p in cmd.split() if p != "-p"] for cmd in commands],
                         [packages.split() for packages in lint_branch.CLIPPY])

    def test_generic_rejection_or_success_never_counts(self):
        for result in ((0, b"", b""), (1, b"", b"other error"), (1, b"receipt", b"")):
            with self.subTest(result=result), self.assertRaises(ValueError), \
                 patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], *result)):
                ci.require_refusal("check_v012_release.py", "source")


if __name__ == "__main__":
    unittest.main()
