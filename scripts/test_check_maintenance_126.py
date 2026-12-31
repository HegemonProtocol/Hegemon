#!/usr/bin/env python3
"""Offline maintenance policy regressions. --source adds read-only product checks."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("scope", Path(__file__).with_name("check_maintenance_126.py"))
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)
SOURCE = None


class ControllerTests(unittest.TestCase):
    def test_workflow_uses_product_commit(self):
        pins = scope.workflow_pins()
        self.assertEqual(pins["source_sha"], "926bb983aca966fb8704523c9e23b520b677c03b")
        self.assertEqual(pins["source_tree"], scope.TREE)
        self.assertEqual(pins["source_digest"], scope.SOURCE_TREE_SHA256)

    def test_disallow_same_checkout(self):
        with self.assertRaisesRegex(ValueError, "separate"):
            scope.check(scope.ROOT)

    def test_require_unmodified_full_history_and_merge(self):
        good = [b"false", " ".join([scope.HEAD, scope.TREE, scope.PARENT, scope.INTEGRATION]).encode(),
                scope.TREE.encode(), b""]
        with patch.object(scope, "git", side_effect=good):
            scope.check_revision(None)
        for index, bad in enumerate([b"true", good[1].replace(scope.PARENT.encode(), scope.WALLET.encode()),
                                     b"other tree", b"?? untracked"]):
            with self.subTest(index=index), patch.object(scope, "git", side_effect=good[:index] + [bad]):
                with self.assertRaises(ValueError):
                    scope.check_revision(None)

    def test_protected_or_unreviewed_edits_rejected_even_with_valid_modes(self):
        good = b":100644 100644 old new M\0node/src/lib.rs\0"
        scope.check_delta(good, scope.sha(good), 1, 0)
        with self.assertRaisesRegex(ValueError, "unreviewed"):
            scope.check_delta(good.replace(b"new", b"other"), scope.sha(good), 1, 0)
        for name in (b"protocol/versioning/src/lib.rs", b"consensus/src/lib.rs",
                     b"release-evidence/v0.12-production/review.json", b"config/mainnet/0.12/smzl.pins.json",
                     b"Cargo.lock", b"wallet/Cargo.toml", b"scripts/v012_authorization.py",
                     b".github/workflows/release.yml", b"circuits/transaction/src/lib.rs"):
            bad = good.replace(b"node/src/lib.rs", name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "protected"):
                scope.check_delta(bad, scope.sha(bad), 1, 0)

    def test_no_modes_removals_or_repeated_paths(self):
        raw = b":100644 100644 old new M\0wallet/src/lib.rs\0"
        for bad in (raw.replace(b"100644 old", b"100755 old"), raw.replace(b" M", b" D"), raw + raw):
            with self.assertRaisesRegex(ValueError, "duplicate, removal or mode"):
                scope.check_delta(bad, scope.sha(bad), bad.count(b"\0") // 2, 0)

    def test_hidden_working_copy_edits_and_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            item = root / "a"
            item.write_bytes(b"ok")
            oid = hashlib.sha1(b"blob 2\0ok").hexdigest().encode()
            entry = b"100644 blob " + oid + b"\ta\0"
            digest, files = scope.check_files(root, entry)
            self.assertEqual(digest, scope.sha(b"a\0file:644:2\0ok\0"))
            self.assertEqual(files, {"a": scope.sha(b"ok")})
            item.write_bytes(b"no")
            with self.assertRaisesRegex(ValueError, "tracked bytes"):
                scope.check_files(root, entry)
            alias = root / "alias"
            alias.symlink_to(item)
            with self.assertRaisesRegex(ValueError, "file type"):
                scope.check_files(root, entry.replace(b"\ta\0", b"\talias\0"))


class ProductTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if SOURCE is None:
            raise unittest.SkipTest("pass --source for product checks")
        cls.root = SOURCE.resolve()
        digest, cls.files = scope.check_files(cls.root, scope.git(cls.root, "ls-tree", "-rz", "--full-tree", scope.HEAD))
        if digest != scope.SOURCE_TREE_SHA256:
            raise ValueError("unreviewed source")
        cls.pins = json.loads((cls.root / scope.PINS).read_bytes())

    def read(self, name):
        return (self.root / name).read_bytes()

    def test_three_baselines(self):
        scope.check_history(self.root)
        self.assertEqual([r[2] for r in scope.DELTAS.values()], [128, 109, 63])
        with patch.object(scope, "DELTAS", {**scope.DELTAS, scope.BASE: scope.DELTAS[scope.WALLET]}):
            with self.assertRaisesRegex(ValueError, "baseline"):
                scope.check_history(self.root)

    def test_build_control_and_extra_native_inputs(self):
        self.assertEqual(scope.check_boundaries(self.read, self.files), self.pins)
        for name in ("wallet/src/poseidon2_v8_source_page.rs", "wallet/src/poseidon2_v8_source_page_tests.rs",
                     "crypto/src/hashes.rs", "scripts/build_smzl_candidate.py", "wallet/src/unreviewed.rs"):
            bad = {**self.files, name: "f" * 64}
            with self.subTest(name=name), self.assertRaises(ValueError):
                scope.check_boundaries(self.read, bad)

    def test_production_authorization_unchanged(self):
        def promoted(name):
            return self.read(name).replace(b"INDEPENDENT_APPROVAL_SHA256 = None",
                                           b'INDEPENDENT_APPROVAL_SHA256 = "unexpected"')
        with self.assertRaisesRegex(ValueError, "authority"):
            scope.check_boundaries(promoted, self.files)
        with self.assertRaisesRegex(ValueError, "authority"):
            scope.check_boundaries(self.read, {**self.files, "release-evidence/v0.12-production/review.json": "new"})

    def test_fixture_lock_and_network_substitution(self):
        fixture = json.loads(self.read(scope.FIXTURE))
        for name in (fixture["source_inputs"][0]["path"], "Cargo.lock", scope.NETWORK,
                     str(Path(scope.FIXTURE).parent / fixture["cases"][0]["proof"]["path"])):
            def changed(path):
                return self.read(path) + (b" " if path == name else b"")
            with self.subTest(name=name), self.assertRaises(ValueError):
                scope.check_boundaries(changed, self.files)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    SOURCE = parser.parse_args().source
    unittest.main(argv=[__file__])
