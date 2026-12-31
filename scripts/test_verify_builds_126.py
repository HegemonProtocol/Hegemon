"""Offline inputs and negative controls. No native replay, network or publication."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_builds_126 as v


class BuildChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_metadata_change(self):
        p = self.root / "jobs"
        p.write_bytes(b"[]")
        pin = v.digest(p.read_bytes())
        self.assertEqual(v.read(p, pin), b"[]")
        p.write_bytes(b"[ ]")
        with self.assertRaises(ValueError):
            v.read(p, pin)

    def test_ignore_no_links(self):
        (self.root / "a").write_bytes(b"abcd")
        (self.root / "b").symlink_to(self.root / "a")
        with self.assertRaises(ValueError):
            v.inventory(self.root)

    def test_wrong_jobs_or_archives(self):
        with self.assertRaises(ValueError):
            v.check_jobs([])
        with self.assertRaises(ValueError):
            v.check_archives(self.root, [])

    def test_only_inapplicable_steps_may_be_skipped(self):
        steps = [dict(name=str(n), conclusion="success") for n in range(20)]
        steps.append(dict(name="Build and check the four native release products on Windows",
                          conclusion="skipped"))
        v.check_steps("linux-x86_64", steps)
        for status in ("skipped", "failure"):
            steps[2]["conclusion"] = status
            with self.assertRaises(ValueError):
                v.check_steps("linux-x86_64", steps)

    def test_native_failures(self):
        folder = self.root / "tests"
        folder.mkdir()
        (folder / "restart.log").write_bytes(
            b"test result: ok. 41 passed; 0 failed; 0 ignored;\ntest result: FAILED")
        with self.assertRaisesRegex(ValueError, "restart results"):
            v.check_tests(self.root, "linux-x86_64")

    def test_enforce_fresh_report_and_subject(self):
        def fake_run(args, **kw):
            output = Path(args[-1])
            output.mkdir()
            (output / "subject.json").write_bytes(b'{}\n')
            (output / "verification.json").write_bytes(b'new')

        with patch.object(v, "check_inputs", return_value=self.root / "mock"), \
                patch.object(v.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "subject"):
                v.verify(self.root, self.root)
            with patch.object(v, "SUBJECT", v.digest(b"{}")):
                with self.assertRaisesRegex(ValueError, "verification.json"):
                    v.verify(self.root, self.root)
                with patch.object(v, "REPORT", v.digest(b"new")):
                    self.assertEqual(v.verify(self.root, self.root), v.digest(b"new"))


if __name__ == "__main__":
    unittest.main()
