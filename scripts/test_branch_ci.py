"""Regression tests for main CI routing, command coverage and fail-closed controls."""
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import branch_ci as ci
import lint_branch


class BranchCI(unittest.TestCase):
    def test_exact_maintenance_files_and_modes(self):
        modes = {name: b"100644 blob" for name in ci.MAINTENANCE.keys() | ci.SUPPORT}
        self.assertTrue(ci.MAINTENANCE.keys().isdisjoint(ci.SUPPORT))
        self.assertTrue(set(("node/src/native/restart.rs", "wallet/src/store/shared_replay.rs",
                             "crypto/src/hashes.rs", "network/src/peer_store.rs",
                             "scripts/build_smzl_candidate.py", ".github/workflows/ntime-rolling.yml",
                             "scripts/audit_branch_binaries.py", "scripts/test_audit_branch_binaries.py")) <= ci.MAINTENANCE.keys())
        read = lambda name: (ci.ROOT / name).read_bytes()
        ci.verify_delta(set(modes), modes, read)
        for path in ("node/src/native/restart.rs", "wallet/src/lib.rs", "docs/releases/V0.12.md",
                     "network/src/service.rs", "scripts/package_v012_candidate.py",
                     ".github/workflows/ntime-rolling.yml", "scripts/audit_branch_binaries.py"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "changed maintenance"):
                ci.verify_delta(set(modes), modes, lambda n: read(n) + (b" " if n == path else b""))
        for mode in (b"100755 blob", b"120000 blob", b"160000 commit"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "file mode"):
                ci.verify_delta(set(modes), {**modes, "node/src/lib.rs": mode}, read)

    def test_maintenance_rejects_unreviewed_files_and_partial_deltas(self):
        modes = {name: b"100644 blob" for name in ci.MAINTENANCE}
        for path in ("Cargo.lock", "node/src/native/other.rs", "wallet/build.rs", ".cargo/config.toml",
                     ".github/workflows/release.yml", "scripts/maintenance/isolated/capture.rs",
                     "scripts/check_v012_release.py", "config/mainnet/0.12/smzl.pins.json"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "unexpected paths"):
                ci.verify_delta(set(modes) | {path}, {**modes, path: b"100644 blob"}, None)
        partial = dict(modes)
        del partial["wallet/src/store/shared_replay.rs"]
        with self.assertRaisesRegex(ValueError, "missing maintenance"):
            ci.verify_delta(set(partial), partial, None)
        with self.assertRaisesRegex(ValueError, "deleted"):
            ci.verify_delta(set(modes), partial, None)

    def test_main_and_pr_use_the_same_maintenance_gate(self):
        for event, ref in (("push", "refs/heads/main"), ("pull_request", "refs/pull/123/merge")):
            env = dict(GITHUB_REF_TYPE="branch", GITHUB_REF=ref, GITHUB_EVENT_NAME=event,
                       GITHUB_BASE_REF="main", GITHUB_HEAD_REF="codex/v0.12.6-maintenance")
            with self.subTest(event=event), patch.dict(ci.os.environ, env, clear=True), \
                 patch.object(sys, "argv", ["branch_ci.py", "audit"]), \
                 patch.object(ci, "verify_inputs") as verify, patch.object(ci, "require_refusal") as reject, \
                 patch.object(ci, "run") as run:
                ci.main()
                verify.assert_called_once_with()
                self.assertEqual([call.args for call in reject.call_args_list],
                                 [("check_v012_release.py", "source"),
                                  ("check_private_spend_launch_authorization.py", "--require-authorized")])
                run.assert_called_once_with(*ci.PYTHON, "scripts/audit_branch_binaries.py")

    def test_ntime_strict_workflow_reconstruction(self):
        # Remove only the two explicit branch arms and unwrap the conditional
        # review. Every trigger, job, timeout, command and argument must match.
        name = ".github/workflows/ntime-rolling.yml"
        workflow = (ci.ROOT / name).read_text()
        route = '          mode="$(' + ci.DRIVER + 'ntime-route)"\n'
        self.assertEqual(workflow.count(route), 2)
        for command in ("ntime-source", "ntime-format"):
            opening = (route + '          if [ "$mode" = branch ]; then\n'
                       + '            ' + ci.DRIVER + command + '\n          else\n')
            self.assertEqual(workflow.count(opening), 1)
            before, body = workflow.split(opening)
            strict, after = body.split("          fi\n", 1)
            workflow = before + re.sub("^  ", "", strict, flags=re.M) + after
        review = "python3 -I -B scripts/check_v012_release.py maintenance-review-inputs\n"
        wrapper = '          if [ "$mode" != branch ]; then\n            ' + review + '          fi\n'
        self.assertEqual(workflow.count(wrapper), 1)
        original = workflow.replace(wrapper, "          " + review)
        self.assertEqual(original.encode(), ci.git("show", ci.NODE + ":" + name))

    def test_ntime_routes_and_both_branch_refusals(self):
        pr = dict(GITHUB_REF_TYPE="branch", GITHUB_REF="refs/pull/2/merge",
                  GITHUB_EVENT_NAME="pull_request", GITHUB_HEAD_REF="fix/checks", GITHUB_BASE_REF="main")
        self.assertTrue(ci.ntime_branch(pr))
        with self.assertRaises(ValueError):
            ci.ntime_branch(dict(pr, GITHUB_REF="refs/tags/v0.12.6"))
        for env in ({}, dict(pr, GITHUB_BASE_REF="other"), dict(pr, GITHUB_EVENT_NAME="workflow_dispatch"),
                    dict(pr, GITHUB_HEAD_REF="codex/combined-test"), dict(pr, GITHUB_HEAD_REF="codex/v0.11.5-x")):
            self.assertFalse(ci.ntime_branch(env))
            for command in ("ntime-source", "ntime-format"):
                with self.subTest(env=env, command=command), patch.dict(ci.os.environ, env, clear=True), \
                     patch.object(sys, "argv", ["branch_ci.py", command]), self.assertRaisesRegex(
                         ValueError, "ordinary main pull request"):
                    ci.main()
        for command in ("ntime-source", "ntime-format"):
            with self.subTest(command=command), patch.dict(ci.os.environ, pr, clear=True), \
                 patch.object(sys, "argv", ["branch_ci.py", command]), patch.object(ci, "git") as git, \
                 patch.object(ci, "verify_inputs") as verify, patch.object(ci, "require_refusal") as reject, \
                 patch.object(ci, command.replace("-", "_")) as check:
                git.side_effect = [b"", b"", ci.NODE_TREE.encode(), b""]
                ci.main()
                verify.assert_called_once_with()
                self.assertEqual([call.args for call in reject.call_args_list],
                                 [("check_v012_release.py", "source"),
                                  ("check_private_spend_launch_authorization.py", "--require-authorized")])
                self.assertEqual(git.call_args_list[1].args, ("checkout", "--quiet", "--detach", ci.NODE))
                check.assert_called_once_with(git.call_args_list[1].kwargs["cwd"])

    def test_ntime_commands_and_checkouts(self):
        node = Path("pinned-node")
        with patch.object(ci, "run") as run:
            ci.ntime_source(node)
        frozen, live = [], []
        for call in run.call_args_list:
            self.assertEqual(call.args[:3], ci.PYTHON)
            self.assertIn(call.kwargs, ({}, {"cwd": node}))
            (frozen if call.kwargs else live).append(" ".join(call.args[3:]))
        self.assertEqual(frozen, ["scripts/check_v012_release.py source",
                                  "scripts/test_check_v012_ntime_candidate.py",
                                  "scripts/check_v012_ntime_inventory.py",
                                  "scripts/test_check_v012_ntime_inventory.py",
                                  "scripts/check_v012_release.py maintenance-review-inputs"])
        self.assertEqual(live, ["scripts/check_v012_inherited.py", "scripts/check_v012_ntime_source.py",
                                "scripts/test_check_v012_ntime_source.py"])
        formatter = Mock()
        with patch.object(ci, "run") as run, patch.object(ci.runpy, "run_path",
                                                         return_value={"formatting": formatter}) as load:
            ci.ntime_format(node)
            run.assert_called_once_with(*ci.PYTHON, "scripts/test_check_qualified_formatting.py", cwd=node)
            load.assert_called_once_with(str(ci.ROOT / "scripts/lint_branch.py"))
            formatter.assert_called_once_with(node)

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
        old = b"SMZL release check failed. release control mismatch DESIGN.md\n"
        for result in ((1, b"", old), (0, b"", b""), (1, b"", b"other error"), (1, b"receipt", b"")):
            with self.subTest(result=result), self.assertRaises(ValueError), \
                 patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], *result)):
                ci.require_refusal("check_v012_release.py", "source")


if __name__ == "__main__":
    unittest.main()
