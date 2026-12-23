#!/usr/bin/env python3
"""Offline checks for wallet tag routing and publication of a reviewed draft."""
from copy import deepcopy
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import wallet_release as wallet

WORKFLOWS = SCRIPTS.parent / ".github/workflows"
VERSION = "0.12.5"
TAG = "wallet-v" + VERSION
LEGACY = "v" + VERSION


class RoutingTests(unittest.TestCase):
    def test_wallet_tags_stay_outside_the_pinned_combined_release(self):
        raw = (WORKFLOWS / "release.yml").read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "6eed4069153bc6bee11097c6bb2ad57cbeb3a7ad0c9a9c70132d1b72ceea8b8b")
        pattern = re.search(r"on:\n  push:\n    tags:\n      - '([^']+)'", raw.decode())[1]
        self.assertEqual(pattern, "v*")
        for tag in ("v0.12.3", "v0.12.4", LEGACY, "v0.13.0-rc1"):
            self.assertTrue(fnmatchcase(tag, pattern))
        for version in ("0.12.2", VERSION, "0.12.10", "0.12.100"):
            tag = wallet.wallet_tag(version)
            self.assertEqual(tag, "wallet-v" + version)
            self.assertFalse(fnmatchcase(tag, pattern))

    def test_reject_ambiguous_versions(self):
        for version in ("", "0.12.0", "0.12.1", "0.12.02", "0.12.2-rc1", "0.13.2", "0x12x2",
                        LEGACY, TAG, VERSION + "\n", " " + VERSION, VERSION + "/extra", "0.12.1２"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                wallet.wallet_tag(version)

    def test_controller_checks_the_route_only_after_source_validation(self):
        workflow = (WORKFLOWS / "qualify-wallet-maintenance.yml").read_text()
        self.assertEqual(workflow.count("permissions:"), 1)
        self.assertIn("\npermissions:\n  contents: read\n", workflow)
        self.assertNotRegex(workflow, r"secrets\.|: write|continue-on-error|gh release|git push")
        classify, qualify = workflow.split("\n  classify:\n", 1)[1].split("\n  qualify:\n", 1)
        self.assertIn("    needs: classify\n", qualify)
        ref = "inputs.source_sha" if "workflow_dispatch:" in workflow else "env.SOURCE_SHA"
        for job in (classify, qualify):
            self.assertIn("ref: ${{ github.sha }}\n          path: controller", job)
            self.assertIn("ref: ${{ " + ref + " }}\n          path: candidate", job)
            self.assertEqual(job.count("persist-credentials: false"), 2)
            self.assertEqual(job.count("fetch-depth: 0"), 1)
        source = "python3 -I -B controller/scripts/check_wallet_maintenance.py source "
        for command in ("run: python3 -I -B controller/scripts/test_wallet_release.py",
                        'tag=$(python3 -I -B controller/scripts/wallet_release.py tag "$WALLET_VERSION")'):
            self.assertEqual(classify.count(command), 1)
            self.assertLess(classify.index(source), classify.index(command))


class QualificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.assets = Path(tmp.name)
        self.identity = dict(version=VERSION, source_sha="a" * 40, controller_sha="b" * 40)
        repo = {"full_name": wallet.REPO}
        success = dict(status="completed", conclusion="success", head_sha=self.identity["controller_sha"])
        self.run = dict(id=123, path=wallet.WORKFLOW, repository=repo, head_repository=repo,
                        event="push", **success)
        jobs = [dict(name="classify", id=1, run_id=123, **success)]
        self.responses = {"actions/runs/123": self.run, "actions/runs/123/jobs?per_page=100": {"jobs": jobs}}
        headers = {
            "linux-x86_64": b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00" + bytes(44),
            "macos-arm64": b"\xcf\xfa\xed\xfe\x0c\0\0\x01" + bytes(56),
            "macos-x86_64": b"\xcf\xfa\xed\xfe\x07\0\0\x01" + bytes(56),
            "windows-x86_64": b"MZ" + bytes(58) + b"\x40\0\0\0PE\0\0\x64\x86",
        }
        sums = b""
        for key, (platform, runner) in enumerate(wallet.RUNNERS.items(), 2):
            jobs.append(dict(name=f"qualify ({platform}, {runner})", id=key, run_id=123, **success))
            products = {name: headers[platform] + name.encode() for name in wallet.gate.filenames(platform)}
            raw, _ = wallet.gate.encode(self.identity, platform, products)
            name = f"hegemon-wallet-{VERSION}-{platform}.tar"
            line = f"{sha256(raw).hexdigest()}  {name}\n"
            self.responses[f"actions/jobs/{key}/logs"] = "2026-12-22T00:00:00Z " + line
            (self.assets / name).write_bytes(raw)
            (self.assets / (name + ".sha256")).write_bytes(line.encode())
            sums += line.encode()
        (self.assets / "SHA256SUMS").write_bytes(sums)

    def verify(self):
        with patch.object(wallet, "api", side_effect=self.responses.__getitem__):
            return wallet.verified_assets(self.identity, 123, self.assets)

    def test_four_packages_and_public_downloads(self):
        files = self.verify()
        self.assertEqual(len(files), 9)

        def download(command, **kwargs):
            self.assertTrue(command[-1].startswith(f"https://github.com/{wallet.REPO}/releases/download/{TAG}/"))
            return (self.assets / command[-1].split("/")[-1]).read_bytes()

        with patch.object(wallet.subprocess, "check_output", side_effect=download):
            wallet.verify_downloads(TAG, files)
            (self.assets / "SHA256SUMS").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "public download"):
                wallet.verify_downloads(TAG, files)
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.verify()

    def test_reject_unqualified_packages(self):
        jobs = self.responses["actions/runs/123/jobs?per_page=100"]["jobs"]
        for obj, delta in [(self.run, dict(head_sha="f" * 40)), (self.run, dict(path="release.yml")),
                           (jobs[-1], dict(conclusion="skipped")), (jobs[0], dict(run_id=999)),
                           (jobs[1], dict(name=jobs[2]["name"]))]:
            with self.subTest(delta=delta), patch.dict(obj, delta), self.assertRaises(ValueError):
                self.verify()
        key = "actions/jobs/2/logs"
        for log in ("", self.responses[key] * 2, re.sub("[0-9a-f]{64}", "0" * 64, self.responses[key])):
            with patch.dict(self.responses, {key: log}), self.assertRaises(ValueError):
                self.verify()
        (self.assets / "hegemon-node").touch()
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.verify()

    def test_no_node_even_in_reviewed_paths(self):
        pins = dict(SOURCE="a" * 40, TREE="b" * 40, VERSION=VERSION, LOCK_SHA256="c" * 64)
        for path in ("node/src/main.rs", "protocol/versioning/src/lib.rs", "Cargo.lock", "wallet/build.rs",
                     ".github/workflows/release.yml"):
            with self.subTest(path=path), patch.multiple(wallet.gate, create=True, **pins), \
                 patch.dict(wallet.gate.REVIEWED, {path: "d" * 64}), self.assertRaisesRegex(ValueError, "full release"):
                wallet.source_identity(self.assets)


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.identity = dict(version=VERSION, source_sha="a" * 40, source_tree="b" * 40,
                             baseline="c" * 40, controller_sha="d" * 40, cargo_lock_sha256="e" * 64)
        self.title = "Hegemon Wallet v" + VERSION
        self.notes = "Wallet-only update for " + self.identity["source_sha"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.assets = Path(tmp.name)
        names = [f"hegemon-wallet-{VERSION}-{platform}.tar{suffix}"
                 for platform in ("linux-x86_64", "macos-arm64", "macos-x86_64", "windows-x86_64")
                 for suffix in ("", ".sha256")] + ["SHA256SUMS"]
        self.hashes = {name: sha256(name.encode()).hexdigest() for name in names}
        for name in names:
            (self.assets / name).write_bytes(name.encode())
        self.draft = dict(id=42, tag_name=TAG, name=self.title, body=self.notes, draft=True,
                          prerelease=False, target_commitish=self.identity["source_sha"],
                          assets=[dict(name=name, digest="sha256:" + digest, state="uploaded", size=len(name))
                                  for name, digest in self.hashes.items()])
        self.tags = {}
        self.writes = []
        self.reads = []
        self.verified = self.mock("verified_assets", return_value=self.hashes)
        self.downloads = self.mock("verify_downloads")
        self.mock("api", side_effect=self.api)

    def mock(self, name, **options):
        replacement = patch.object(wallet, name, **options)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def api(self, path, data=None):
        if data is not None:
            self.assertEqual(path, "releases/42")
            self.writes.append(deepcopy(data))
            self.draft.update(data)
            self.tags[TAG] = self.identity["source_sha"]
            return deepcopy(self.draft)
        self.reads.append((len(self.writes), path))
        if path == "releases/42":
            return deepcopy(self.draft)
        if path == "releases/latest":
            return dict(id=1, tag_name="v0.12.3", target_commitish="e" * 40)
        if path.startswith("git/matching-refs/tags/"):
            prefix = path.removeprefix("git/matching-refs/tags/")
            return [dict(ref="refs/tags/" + tag, object=dict(type="commit", sha=sha))
                    for tag, sha in self.tags.items() if tag.startswith(prefix)]
        self.fail("Unexpected GitHub request " + path)

    def invoke(self, publish=None):
        # Keep simulated success messages out of real qualification logs.
        with patch("builtins.print"):
            wallet.release(self.identity, 123, 42, self.assets, self.title, self.notes, publish=publish)

    def test_preflight_is_read_only(self):
        self.invoke()
        self.verified.assert_called_once_with(self.identity, 123, self.assets)
        self.assertIn((0, "releases/42"), self.reads)
        self.downloads.assert_not_called()
        self.assertFalse(self.writes)

    def test_publish_once_and_read_back(self):
        self.invoke(TAG)
        self.assertEqual(self.writes, [dict(draft=False, prerelease=False, make_latest="false",
                                            target_commitish=self.identity["source_sha"], tag_name=TAG)])
        self.assertIn((1, "releases/42"), self.reads)
        self.assertIn((1, "releases/latest"), self.reads)
        self.assertIn((1, "git/matching-refs/tags/" + TAG), self.reads)
        self.downloads.assert_called_once_with(TAG, self.hashes)

    def test_no_retry_after_uncertain_publication(self):
        def uncertain(path, data=None):
            reply = self.api(path, data)
            if data is not None:
                raise TimeoutError
            return reply

        with patch.object(wallet, "api", side_effect=uncertain), self.assertRaises(TimeoutError):
            self.invoke(TAG)
        self.assertEqual(len(self.writes), 1)

    def assert_refused(self, tag=TAG):
        with self.assertRaises(ValueError):
            self.invoke(tag)
        self.assertFalse(self.writes)

    def test_reject_other_publication_targets(self):
        for tag in (LEGACY, "wallet-v0.12.6", TAG + " ", ""):
            with self.subTest(tag=tag):
                self.assert_refused(tag)
        for tag in (TAG, LEGACY):
            with self.subTest(existing=tag), patch.dict(self.tags, {tag: self.identity["source_sha"]}):
                self.assert_refused()

    def test_reject_changed_draft(self):
        for key, other in dict(id=41, tag_name=LEGACY, target_commitish="f" * 40,
                               name="Different", body=self.notes + "!", draft=False, prerelease=True).items():
            with self.subTest(field=key), patch.dict(self.draft, {key: other}):
                self.assert_refused()

    def test_reject_legacy_download_link_even_if_notes_match(self):
        self.notes = self.draft["body"] = f"https://github.com/{wallet.REPO}/releases/download/{LEGACY}/x.tar"
        self.assert_refused()

    def test_reject_changed_or_extra_assets(self):
        assets = self.draft["assets"]
        for change in (dict(name="hegemon-node"), dict(digest="sha256:" + "0" * 64), dict(state="new"), dict(size=0)):
            with self.subTest(change=change), patch.dict(assets[0], change):
                self.assert_refused()
        for altered in (assets[:-1], assets[:-1] + [assets[0]], assets + [dict(assets[0], name="hegemon-node")]):
            with self.subTest(count=len(altered)), patch.dict(self.draft, assets=altered):
                self.assert_refused()


if __name__ == "__main__":
    unittest.main()
