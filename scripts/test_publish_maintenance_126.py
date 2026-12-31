"""Offline publication checks. All release writes go to the mocked API."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish_maintenance_126 as release


class Publication(unittest.TestCase):
    def setUp(self):
        self.assertEqual(release.TAG, "v0.12.6")
        self.assertEqual(release.REPOS, ("HegemonProtocol/Hegemon",))
        self.assertEqual(release.SUMS, ("SHA256SUMS", "SHA256SUMS-v0.12.6"))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        notes = Path(temp.name) / "V0.12.6.md"
        notes.write_text("Synthetic maintenance notes")
        for mock in (patch.object(release, "NOTES", notes),
                     patch.object(release, "NOTES_DIGEST", release.scope.sha(notes.read_bytes()))):
            mock.start()
            self.addCleanup(mock.stop)
        self.repo = release.REPOS[0]
        self.files = {name: release.scope.sha(name.encode()) for name in release.expected_names()}
        for name in release.SUMS:
            self.files[name] = release.scope.sha(release.checksum_bytes(self.files))
        mock = patch.object(release, "CHECKSUM", self.files["SHA256SUMS"])
        mock.start()
        self.addCleanup(mock.stop)
        self.record = dict(release.decision(), files=self.files, drafts={self.repo: 12})
        self.draft = dict(id=12, name=release.TITLE, tag_name=release.TAG, target_commitish=release.scope.HEAD,
                          body=release.NOTES.read_text(), draft=True, prerelease=False,
                          html_url="https://example.invalid", assets=[
                              dict(name=n, state="uploaded", digest="sha256:" + v, size=1)
                              for n, v in self.files.items()])
        self.writes = []
        self.tag = []
        mock = patch.object(release, "api", side_effect=self.api)
        mock.start()
        self.addCleanup(mock.stop)

    def api(self, repo, path, method="GET", data=None):
        self.assertEqual(repo, self.repo)
        if path.startswith("git/matching-refs/"):
            return self.tag
        if path == "releases/latest":
            return self.draft
        if path == "releases/11" and method == "GET":
            return deepcopy(self.draft)
        self.assertEqual(path, "releases/12")
        if method != "GET":
            self.assertEqual(method, "PATCH")
            self.assertEqual(data, dict(draft=False, make_latest="true"))
            self.writes.append(path)
            self.draft["draft"] = False
            self.tag = [dict(ref="refs/tags/" + release.TAG,
                             object=dict(type="commit", sha=release.scope.HEAD))]
        return deepcopy(self.draft)

    def blocked(self):
        with self.assertRaises(ValueError):
            release.publish(self.repo, self.record)
        self.assertFalse(self.writes)

    def test_only_promote_matching_draft_once(self):
        self.assertEqual(len(self.files), 44)
        release.publish(self.repo, self.record)
        release.publish(self.repo, self.record)
        release.publish(self.repo, self.record, verify_only=True)
        self.assertEqual(self.writes, ["releases/12"])

    def test_wrong_source_tag_notes_or_release(self):
        for key, bad in (("target_commitish", "main"), ("tag_name", "v0.12.2"),
                         ("body", "other"), ("prerelease", True), ("name", "other")):
            with self.subTest(key=key), patch.dict(self.draft, {key: bad}):
                self.blocked()

    def test_existing_tag_is_never_overwritten(self):
        self.tag = [dict(ref="refs/tags/" + release.TAG, object=dict(type="commit", sha="a" * 40))]
        self.blocked()

    def test_missing_and_duplicate_files(self):
        assets = self.draft["assets"]
        self.draft["assets"] = assets[:-1]
        self.assertEqual(release.check_release(self.draft, self.files, partial=True), [assets[-1]["name"]])
        self.blocked()
        self.draft["assets"].append(assets[0])
        self.blocked()

    def test_wrong_asset_digest_or_upload_state(self):
        for key, bad in (("digest", "sha256:" + "a" * 64), ("size", 0),
                         ("state", "starter"), ("name", "unreviewed")):
            with self.subTest(key=key), patch.dict(self.draft["assets"][0], {key: bad}):
                self.blocked()

    def test_record_requires_complete_evidence(self):
        for key, bad in (("isolated_payments_sha256", "0"*64), ("source", "b" * 40), ("tag", "v0.12.2"), ("run", 1), ("controller", "c" * 40),
                         ("notes", ""), ("files", {}), ("drafts", {})):
            with self.subTest(key=key), patch.dict(self.record, {key: bad}):
                self.blocked()
        self.files["wallet-macos-arm64"] = "a" * 64
        self.blocked()

    def test_rewritten_checksum_still_fails(self):
        self.files["wallet-macos-arm64"] = "a" * 64
        for name in release.SUMS:
            self.files[name] = release.scope.sha(release.checksum_bytes(self.files))
        self.blocked()

    def test_mixed_provenance_and_single_destination(self):
        for fields in (dict(drafts={self.repo: 11}), dict(drafts={"other/repo": 12}),
                       dict(origins={"hosted_attempt_1": ["macos-arm64"]}),
                       dict(subject_sha256="a" * 64), dict(production_authorized=True),
                       dict(additional_approval=True)):
            with self.subTest(fields=fields), patch.dict(self.record, fields):
                self.blocked()

    def test_invalid_payment_or_local_bytes_stop_before_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(release.scope, "check"), \
                patch.object(release, "api") as api, \
                patch("verify_builds_126.verify") as verify:
            work = Path(tmp)
            (work / "successor/staged-assets").mkdir(parents=True)
            verify.return_value = "wrong"
            with self.assertRaisesRegex(ValueError, "payment evidence"):
                release.stage(work, work)
            verify.return_value = release.PAYMENTS
            with self.assertRaisesRegex(ValueError, "asset inventory"):
                release.stage(work, work)
            api.assert_not_called()

    def test_draft_is_private_and_resumable(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(release.scope, "check"), \
                patch.object(release, "api") as api, \
                patch("verify_builds_126.verify", return_value=release.PAYMENTS), \
                patch.object(release.subprocess, "run") as upload:
            work = Path(tmp)
            folder = work / "successor/staged-assets"
            folder.mkdir(parents=True)
            for name in self.files:
                (folder / name).write_bytes(release.checksum_bytes(self.files)
                                            if name in release.SUMS else name.encode())
            partial = deepcopy(self.draft)
            absent = partial["assets"].pop()["name"]
            api.side_effect = [[], [partial], self.draft]
            release.stage(work, work)
            self.assertEqual(upload.call_args.args[0], ["gh", "release", "upload",
                             release.TAG, "--repo", self.repo, str(folder / absent)])
            self.assertTrue(all(len(call.args) == 2 for call in api.call_args_list))
            self.assertEqual(json.loads((work / "successor/publication.json").read_bytes()),
                             self.record)

    def test_verify_only_has_no_write(self):
        with self.assertRaises(ValueError):
            release.publish(self.repo, self.record, verify_only=True)
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
