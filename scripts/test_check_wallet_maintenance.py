#!/usr/bin/env python3
"""Offline wallet classifier, workflow and native bundle regression tests."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import importlib.util
import hashlib
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "maintenance", Path(__file__).with_name("check_wallet_maintenance.py"))
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

COMMIT = "bc270d4c3debee26e84856360c83d72320b43252"
VERSION = "0.12.5"
PLATFORM = "linux-x86_64"
ELF = b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00" + bytes(44)


def tree(files):
    def row(name, raw):
        oid = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
        return f"100644 blob {oid}\t{name}\0".encode()
    return b"".join(row(name, files[name]) for name in sorted(files))


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.base = {gate.LIB: gate.VERSION_LINE + b"\nmod keys;\n", "Cargo.lock": b"locked"}
        self.tip = {**self.base, **{name: name.encode() for name in gate.REVIEWED},
                    gate.LIB: b'pub const RELEASE_VERSION: &str = "0.12.5";\nmod keys;\n'}
        for name, data in self.tip.items():
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
        pins = {name: gate.sha(self.tip[name]) for name in gate.REVIEWED}
        self.enter_patch(patch.object(gate, "REVIEWED", pins))
        self.enter_patch(patch.object(gate, "LOCK_SHA256", gate.sha(b"locked")))
        self.enter_patch(patch.object(gate, "git", side_effect=self.git))
        self.dirty = b""
        self.control_dirty = False
        self.shallow = b"false"

    def enter_patch(self, control):
        self.addCleanup(control.stop)
        control.start()

    def git(self, root, *args):
        if args[:2] == ("cat-file", "blob"):
            if root == gate.ROOT:
                relative = args[2].split(":")[1]
                return b"" if self.control_dirty else (root / relative).read_bytes()
            for files in (self.base, self.tip):
                for name, (_, oid) in gate.inventory(tree(files)).items():
                    if oid == args[2]:
                        return files[name]
            raise AssertionError("missing blob")
        responses = {
            ("rev-parse", "--show-toplevel"): str(self.root).encode(),
            ("rev-parse", "HEAD"): COMMIT.encode() if root == self.root else b"b" * 40,
            ("rev-parse", "--is-shallow-repository"): self.shallow,
            ("merge-base", "--is-ancestor", gate.BASE, COMMIT): b"",
            ("rev-parse", COMMIT + "^{tree}"): b"0af9261d1032ddcc94d9a5616796094469b2703e",
            ("ls-tree", "-rz", "--full-tree", gate.BASE): tree(self.base),
            ("ls-tree", "-rz", "--full-tree", COMMIT): tree(self.tip),
            ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored"): self.dirty,
        }
        return responses[args]

    def source(self):
        return gate.source(self.root, COMMIT, VERSION)

    def test_reviewed_exact_patch(self):
        record = self.source()
        self.assertEqual(record["baseline"], "590a90a85dd9ce17e547fc1f3f726cc05007cd62")
        self.assertEqual(record["source_sha"], COMMIT)
        self.assertEqual(record["controller_sha"], "b" * 40)

    def test_reject_mixed_p2p_or_release_changes_even_with_new_wallet_label(self):
        for name in ("network/src/service.rs", "node/src/native/mainnet_launch_tests.rs",
                     "protocol/versioning/src/lib.rs", "consensus/src/pow.rs", "wallet/Cargo.toml",
                     "wallet/src/private_spend_rpc.rs", "wallet/build.rs", "walletd/src/main.rs",
                     ".cargo/config.toml", "config/mainnet/0.12/smzl.pins.json",
                     ".github/workflows/qualify-wallet-maintenance.yml", "scripts/check_wallet_maintenance.py",
                     ".github/workflows/bounded-private-spend.yml", "scripts/bounded_private_spend/check.py",
                     "formal/lean/Hegemon/Policy/BoundedPrivateSpend.lean", "wallet/src/store.rs",
                     "circuits/transaction/src/private_spend.rs", "Cargo.lock", "folder/line\nbreak"):
            with self.subTest(name=name), patch.dict(self.tip, {name: b"changed"}):
                with self.assertRaisesRegex(ValueError, "full release required"):
                    self.source()

    def test_reject_dirty_controller(self):
        self.control_dirty = True
        with self.assertRaisesRegex(ValueError, "uncommitted controller"):
            self.source()

    def test_reject_wrong_tree_or_lock(self):
        for field in ("TREE", "LOCK_SHA256"):
            with self.subTest(field=field), patch.object(gate, field, "f" * 64):
                # The checkout reports the real tree even if the controller pin differs.
                with self.assertRaisesRegex(ValueError, "tree or dependency lock"):
                    self.source()

    def test_reject_bad_request(self):
        for bad in ("HEAD", "v0.12.0", "a" * 39, "A" * 40, "--help", COMMIT + "\n"):
            with self.assertRaises(ValueError):
                gate.request(bad, VERSION)
        for bad in ("0.12.0", "0.12.1", "0.12.2", "0.12.3", "0.12.4", "0.12.6", "0.12.02", "0.13.0", "0.12.3-rc1", "v0.12.3"):
            with self.assertRaises(ValueError):
                gate.request(COMMIT, bad)
        with self.assertRaisesRegex(ValueError, "source SHA"):
            gate.source(self.root, "d" * 40, VERSION)
        with self.assertRaisesRegex(ValueError, "separate"):
            gate.source(gate.ROOT, COMMIT, VERSION)

    def test_reject_incomplete_or_substituted_patch(self):
        path = "wallet/src/private_spend.rs"
        self.tip[path] = b"other bytes"
        with self.assertRaisesRegex(ValueError, "unreviewed"):
            self.source()
        del self.tip[path]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.source()

    def test_reject_wrong_predecessor_or_unchanged_version(self):
        with patch.dict(self.base, {gate.LIB: b"pub use protocol_versioning::RELEASE_VERSION;"}):
            with self.assertRaisesRegex(ValueError, "label"):
                self.source()
        self.tip[gate.LIB] = self.base[gate.LIB]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.source()

    def test_reject_version_edits_outside_literal(self):
        self.tip[gate.LIB] += b"mod extra;"
        with self.assertRaisesRegex(ValueError, "label"):
            self.source()

    def test_reject_ignored_files_shallow_and_off_index_bytes(self):
        self.shallow = b"true"
        with self.assertRaisesRegex(ValueError, "full history"):
            self.source()
        self.shallow = b"false"
        self.dirty = b"!! ignored\0"
        with self.assertRaisesRegex(ValueError, "dirty"):
            self.source()
        self.dirty = b""
        (self.root / "Cargo.lock").write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "checkout bytes"):
            self.source()

    def test_reject_symlink_gitlink_duplicate_and_mode_only(self):
        original = tree(self.tip)
        for forged in (original.replace(b"100644", b"120000", 1),
                       original.replace(b"100644 blob", b"160000 commit", 1),
                       original + original):
            with self.assertRaises(ValueError):
                gate.inventory(forged)
        for path in ("wallet/src/private_spend.rs", "Cargo.lock"):
            new = gate.inventory(original)
            new[path] = ("100755", new[path][1])
            with self.assertRaises(ValueError):
                gate.check_delta(gate.inventory(tree(self.base)), new, self.tip.__getitem__,
                                 self.base[gate.LIB], VERSION)

    def test_reject_deleted_required_wallet_file(self):
        path = "wallet/src/private_spend.rs"
        self.base[path] = b"previous"
        del self.tip[path]
        with self.assertRaisesRegex(ValueError, "deletion"):
            self.source()


class BundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # Do not mix synthetic output and checksums with real runner logs.
        log = redirect_stdout(io.StringIO())
        log.__enter__()
        self.addCleanup(log.__exit__, None, None, None)
        self.path = self.root / "products.tar"
        self.identity = dict(source_sha=COMMIT, controller_sha="b" * 40, version=VERSION)
        self.binaries = {name: ELF + name.encode() for name in gate.PRODUCTS}

    def test_all_native_bundles_and_fresh_extraction(self):
        headers = {
            PLATFORM: ELF + bytes(1024 * 1024),
            "macos-arm64": b"\xcf\xfa\xed\xfe\x0c\0\0\x01" + bytes(56),
            "macos-x86_64": b"\xcf\xfa\xed\xfe\x07\0\0\x01" + bytes(56),
            "windows-x86_64": b"MZ" + bytes(58) + b"\x40\0\0\0PE\0\0\x64\x86",
        }
        self.assertEqual(headers.keys(), gate.native.PLATFORMS.keys())
        for platform, header in headers.items():
            with self.subTest(platform=platform):
                products = {name: header + name.encode() for name in gate.filenames(platform)}
                self.path.write_bytes(gate.encode(self.identity, platform, products)[0])
                digest = gate.sha(self.path.read_bytes())
                dest = self.root / platform
                record = gate.verify(self.identity, platform, self.path, digest, dest)
                self.assertFalse(record["publishable"] or record["production_authorized"])
                self.assertEqual(set(record["products"]), set(products))
                for name, data in products.items():
                    self.assertEqual((dest / name).read_bytes(), data)
                    self.assertEqual(record["products"][name]["sha256"], gate.sha(data))
                with self.assertRaises(FileExistsError):
                    gate.verify(self.identity, platform, self.path, digest, dest)

    def test_reject_archive_tamper_even_with_recomputed_external_hash(self):
        raw = gate.encode(self.identity, PLATFORM, self.binaries)[0]
        for damaged in (raw + b"x", raw.replace(ELF + b"wallet", ELF + b"wallEt", 1),
                        raw.replace(b"walletd\0", b"../evil\0", 1),
                        raw.replace(b'"publishable": false', b'"publishable": true ')):
            self.assertNotEqual(raw, damaged)
            self.path.write_bytes(damaged)
            with self.assertRaises((ValueError, gate.tarfile.TarError)):
                gate.verify(self.identity, PLATFORM, self.path, gate.sha(damaged))

    def test_reject_external_digest_or_controller_mismatch(self):
        raw = gate.encode(self.identity, PLATFORM, self.binaries)[0]
        self.path.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            gate.verify(self.identity, PLATFORM, self.path, "0" * 64)
        with self.assertRaisesRegex(ValueError, "manifest mismatch"):
            gate.verify(dict(self.identity, controller_sha=COMMIT), PLATFORM, self.path, gate.sha(raw))

    def test_reject_node_missing_product_and_wrong_architecture(self):
        for binaries in ({**self.binaries, "hegemon-node": ELF}, {"wallet": ELF},
                         {**self.binaries, "walletd": b"not an ELF"}):
            with self.assertRaises(ValueError):
                gate.encode(self.identity, PLATFORM, binaries)

    def test_missing_ignored_proof_is_fatal(self):
        with patch.object(gate.subprocess, "run", return_value=gate.subprocess.CompletedProcess(
                [], 0, stdout="test result: ok. 0 passed; 0 failed; 0 ignored;")), \
             patch.dict(gate.build, output=lambda *args: b"host: x86_64-unknown-linux-gnu\nrelease: 1.91.1\n"):
            with self.assertRaisesRegex(ValueError, "two-proof"):
                gate.qualify(self.root, self.identity, PLATFORM, self.root / "out")

    def test_native_path_with_mocked_build_and_wrong_label(self):
        def run(args, cwd, check, env, **options):
            if "--ignored" in args:
                self.assertIn("solo_recovery_source_proof_spends_child", args)
                self.assertEqual(env["CARGO_NET_OFFLINE"], "true")
                return gate.subprocess.CompletedProcess(args, 0, stdout=(
                    "test async_sync::tests::solo_recovery_source_proof_spends_child ... ok\n"
                    "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured;"))
            self.assertIn("--locked", args)
            self.assertTrue(check)
            self.assertEqual(env["CARGO_NET_OFFLINE"], "false" if args[1] == "fetch" else "true")
            if args[1] == "build":
                folder = Path(env["CARGO_TARGET_DIR"]) / "release"
                folder.mkdir(exist_ok=True)
                for name, raw in self.binaries.items():
                    (folder / name).write_bytes(raw)

        for last in ("0.12.0", VERSION):
            versions = [b"host: x86_64-unknown-linux-gnu\nrelease: 1.91.1\n",
                        b"wallet 0.12.5", b"walletd 0.12.5", f"private-spend {last}".encode()]
            dest = self.root / "out"
            with patch.object(gate, "source", return_value=self.identity), \
                 patch.object(gate.subprocess, "run", side_effect=run) as runner, \
                 patch.dict(gate.build, output=lambda *args: versions.pop(0)), \
                 patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(self.root / "summary")}):
                if last != VERSION:
                    with self.assertRaisesRegex(ValueError, "version or bytes"):
                        gate.qualify(self.root, self.identity, PLATFORM, dest)
                    self.assertFalse(dest.exists())
                else:
                    result = gate.qualify(self.root, self.identity, PLATFORM, dest)
                    self.assertEqual(result["commands"], gate.COMMANDS)
                    self.assertEqual(runner.call_count, 5)
                    self.assertIn(COMMIT, (self.root / "summary").read_text())


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = (gate.ROOT / ".github/workflows/qualify-wallet-maintenance.yml").read_text()

    def test_exact_push_trigger_and_candidate(self):
        workflow = self.workflow
        self.assertEqual(workflow.split("permissions:", 1)[0].split("on:\n", 1)[1],
                         "  push:\n    branches: ['codex/qualify-wallet-v0125']\n\n")
        self.assertNotRegex(workflow, r"workflow_dispatch|inputs[.:]|pull_request|workflow_call")
        guard = ("    if: github.repository == 'HegemonProtocol/Hegemon' && "
                 "github.ref == 'refs/heads/codex/qualify-wallet-v0125' && !github.event.deleted")
        self.assertEqual(workflow.splitlines().count(guard), 2)
        self.assertEqual(re.findall(r"^\s*(SOURCE_SHA|WALLET_VERSION): (.*)$", workflow, re.M), [
            ("SOURCE_SHA", "'bc270d4c3debee26e84856360c83d72320b43252'"),
            ("WALLET_VERSION", "'0.12.5'"),
        ])
        self.assertIn("needs: classify", workflow)

    def test_read_only_separate_controller_and_source(self):
        workflow = self.workflow
        self.assertEqual(workflow.split("permissions:\n")[1].split("\nenv:", 1)[0],
                         "  contents: read\n")
        self.assertEqual(workflow.count("permissions:"), 1)
        self.assertNotRegex(workflow, r"secrets\.|: write|continue-on-error|gh release|git push")
        for job in workflow.split("\n  classify:\n", 1)[1].split("\n  qualify:\n"):
            self.assertEqual(job.count("ref: ${{ github.sha }}\n          path: controller"), 1)
            self.assertEqual(job.count("ref: ${{ env.SOURCE_SHA }}\n          path: candidate"), 1)
            self.assertEqual(job.count("persist-credentials: false"), 2)
            self.assertEqual(job.count("fetch-depth: 0"), 1)
        self.assertIn("controller/scripts/check_wallet_maintenance.py source", workflow)
        self.assertIn("controller/scripts/check_wallet_maintenance.py qualify", workflow)
        self.assertIn("if-no-files-found: error", workflow)
        checkout = "actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5"
        self.assertEqual(re.findall(r"uses: (\S+)", workflow), [
            checkout, checkout, checkout, checkout,
            "dtolnay/rust-toolchain@29eef336d9b2848a0b548edc03f92a220660cdb8",
            "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
        ])

    def test_native_runners_and_windows_checkout(self):
        workflow = self.workflow
        matrix = re.findall(r"- platform: (\S+)\n +runner: (\S+)", workflow)
        self.assertEqual(matrix, [
            ("linux-x86_64", "ubuntu-24.04"), ("macos-arm64", "macos-15"),
            ("macos-x86_64", "macos-15-intel"), ("windows-x86_64", "windows-2025"),
        ])
        self.assertEqual(dict(matrix).keys(), gate.native.PLATFORMS.keys())
        self.assertIn("toolchain: '1.91.1'", workflow)
        self.assertIn("RUSTUP_TOOLCHAIN: '1.91.1'", workflow)
        self.assertEqual(workflow.count("sys.version_info >= (3, 10)"), 3)
        global_env = workflow.split("\njobs:\n", 1)[0]
        self.assertIn("GIT_CONFIG_COUNT: '2'", global_env)
        for i, (key, value) in enumerate([("core.autocrlf", "false"), ("core.longpaths", "true")]):
            self.assertIn(f"GIT_CONFIG_KEY_{i}: {key}\n  GIT_CONFIG_VALUE_{i}: '{value}'", global_env)
        windows = workflow.split("shell: python -I -B {0}\n        run: |\n", 1)[1].split("\n      - uses:", 1)[0]
        self.assertIn("vcvars64.bat", windows)
        self.assertIn('for key in ("PATH", "INCLUDE", "LIB"):', windows)
        self.assertIn('shutil.which("link.exe")', windows)
        self.assertIn("linker.is_relative_to(path(vs).resolve())", windows)
        self.assertIn('"qualify", "--source", "candidate"', windows)
        compile("\n".join(line[10:] for line in windows.splitlines()), "windows-qualify", "exec")


if __name__ == "__main__":
    unittest.main()
