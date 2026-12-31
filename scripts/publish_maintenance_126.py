#!/usr/bin/env python3
"""Stage matching drafts locally. Publish only the recorded draft in the current repository."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_maintenance_126 as scope

require = scope.require
TAG = "v0.12.6"
TITLE = "Hegemon v0.12.6 — Node restarts and wallet recovery"
REPOS = ("HegemonProtocol/Hegemon",)
CONTROLLER = "3a927f749d95044a9f3f14548d96a02f8a1a9f4b"
RUN = 52850164098
# Exact report of three first-attempt hosted successes and a local Apple silicon build.
PAYMENTS = "3af9e1afe952ca55220197894d0707e7e21d77b10ec0b2eeaf37e8e990ab7bdd"
SUBJECT = "2bcfd41355ea33cd36ef43d056db76bab1b12fcb1e7a82ecdcda818126162500"
CHECKSUM = "1fddbc24cb5f5aaec271b9eb58d0907f946b5cc76f124be7a5174203ba9cead5"
NOTES_DIGEST = "6866dd00f2f9845853c25d22999d0efbfa222cd516f85d3ed871b9f54262c444"
ORIGINS = {"local": ["macos-arm64"], "hosted_attempt_1": ["linux-x86_64", "macos-x86_64", "windows-x86_64"]}
NOTES = HERE.parent / "docs/releases/V0.12.6.md"
RECORD = HERE.parent / "config/maintenance/v0.12.6.json"
SUMS = ("SHA256SUMS", "SHA256SUMS-v0.12.6")


def api(repo, path, method="GET", data=None):
    require(repo in REPOS, "unexpected release repository")
    cmd = ["gh", "api", "--method", method, f"repos/{repo}/{path}"]
    payload = None
    if data is not None:
        cmd.extend(["--input", "-"])
        payload = json.dumps(data).encode()
    return json.loads(subprocess.check_output(cmd, input=payload, timeout=90))


def expected_names():
    names = {"smzl.json", "smzl.pins.json", *SUMS}
    for platform in ("linux-x86_64", "macos-x86_64", "macos-arm64", "windows-x86_64"):
        for kind in ("artifacts", "assets"):
            names.add(f"hegemon-release-{kind}-{platform}.json")
        for binary in ("hegemon-node", "private-spend", "wallet", "walletd"):
            name = f"{binary}-{platform}" + (".exe" if platform.startswith("windows") else "")
            names.update([name, name + ".sha256"])
    return names


def checksum_bytes(files):
    return "".join(f"{files[name]}  {name}\n" for name in sorted(set(files) - set(SUMS))).encode()


def require_run():
    require(RUN > 0 and re.fullmatch("[0-9a-f]{40}", CONTROLLER), "unreviewed build or run")


def validate_files(files):
    require(set(files) == expected_names() and
            all(re.fullmatch("[0-9a-f]{64}", x) for x in files.values()), "wrong asset inventory")
    require(scope.sha(checksum_bytes(files)) == CHECKSUM and
            all(files[name] == CHECKSUM for name in SUMS), "unreviewed asset digest")


def decision():
    require_run()
    require(scope.sha(NOTES.read_bytes()) == NOTES_DIGEST, "release notes changed")
    return dict(isolated_payments_sha256=PAYMENTS, subject_sha256=SUBJECT,
                tag=TAG, source=scope.HEAD, run=RUN, controller=CONTROLLER,
                origins=ORIGINS, notes=NOTES_DIGEST, production_authorized=False)


def validate(record):
    meta = decision()
    require(set(record) == set(meta) | {"files", "drafts"} and
            all(record[k] == v for k, v in meta.items()) and
            record["production_authorized"] is False, "unreviewed release record")
    validate_files(record["files"])
    require(set(record["drafts"]) == set(REPOS) and
            all(type(n) is int and n > 0 for n in record["drafts"].values()), "missing draft")


def check_release(release, files, *, draft=True, partial=False):
    require(release["tag_name"] == TAG and release["target_commitish"] == scope.HEAD
            and release["draft"] is draft and release["prerelease"] is False
            and release["name"] == TITLE
            and release["body"].replace("\r\n", "\n").strip() == NOTES.read_text().strip(),
            "release identity, notes or publication state differs")
    seen = set()
    for asset in release["assets"]:
        name = asset["name"]
        require(name not in seen and name in files and asset["state"] == "uploaded"
                and asset["size"] > 0 and asset["digest"] == "sha256:" + files[name],
                "unexpected, duplicate or changed release asset " + name)
        seen.add(name)
    require(partial or seen == set(files), "incomplete release")
    return sorted(set(files) - seen)


def check_tag(repo, published):
    refs = api(repo, "git/matching-refs/tags/" + TAG)
    found = [r["object"] for r in refs if r["ref"] == "refs/tags/" + TAG]
    if published:
        require(len(found) == 1 and found[0]["type"] == "commit" and
                found[0]["sha"] == scope.HEAD, "unexpected tag target")
    else:
        require(not found, "tag already exists")


def stage(work, source):
    import verify_builds_126
    record = decision()
    scope.check(source)
    require(verify_builds_126.verify(work, source) == PAYMENTS, "payment evidence changed")
    folder = work / "successor" / "staged-assets"
    require(folder.is_dir() and not folder.is_symlink(), "invalid staging directory")
    files = {}
    for path in folder.iterdir():
        require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1,
                "non-regular release file")
        files[path.name] = scope.sha(path.read_bytes())
    validate_files(files)
    record.update(files=files, drafts={})
    output_path = work / "successor" / "publication.json"
    require(not output_path.exists(), "publication record already exists")
    drafts = {}
    for repo in REPOS:
        check_tag(repo, False)
        matches = [r for r in api(repo, "releases?per_page=100") if r["tag_name"] == TAG]
        require(len(matches) <= 1, "multiple existing releases for the tag")
        if matches:
            check_release(matches[0], files, partial=True)
            drafts[repo] = matches[0]
    for repo in REPOS:
        item = drafts.get(repo) or api(repo, "releases", "POST", {
            "tag_name": TAG, "target_commitish": scope.HEAD, "draft": True, "prerelease": False,
            "name": TITLE, "body": NOTES.read_text()})
        need = check_release(item, files, partial=True)
        print(repo, "draft", item["id"], "pending files", len(need), flush=True)
        if need:
            subprocess.run(["gh", "release", "upload", TAG, "--repo", repo,
                            *(str(folder / n) for n in need)], check=True, timeout=900)
        check_release(api(repo, f"releases/{item['id']}"), files)
        record["drafts"][repo] = item["id"]
        print(repo, "verified all", len(files), "draft asset hashes", flush=True)
    validate(record)
    with output_path.open("x") as output:
        json.dump(record, output, indent=2, sort_keys=True)
        output.write("\n")


def publish(repo, record, *, verify_only=False):
    validate(record)
    require(repo in REPOS, "unexpected release repository")
    path = f"releases/{record['drafts'][repo]}"
    current = api(repo, path)
    require(current["id"] == record["drafts"][repo], "draft ID differs")
    if current["draft"] and not verify_only:
        check_tag(repo, False)
        check_release(current, record["files"])
        api(repo, path, "PATCH", {"draft": False, "make_latest": "true"})
        current = api(repo, path)
    check_release(current, record["files"], draft=False)
    check_tag(repo, True)
    require(api(repo, "releases/latest")["id"] == current["id"], "unexpected latest release")
    print(current["html_url"], "verified target and all", len(record["files"]), "digests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--stage", type=Path, metavar="WORK")
    modes.add_argument("--publish", action="store_true")
    modes.add_argument("--verify", action="store_true")
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    if args.stage and not args.source:
        parser.error("staging requires --source")
    if not args.stage and args.source:
        parser.error("payment inputs only apply to staging")
    if args.stage:
        stage(args.stage.resolve(strict=True), args.source.resolve(strict=True))
    elif args.verify:
        for destination in REPOS:
            publish(destination, json.loads(RECORD.read_bytes()), verify_only=True)
    else:
        require(os.environ.get("GITHUB_ACTIONS") == "true"
                and os.environ.get("GITHUB_REF") == "refs/heads/codex/maintenance-release"
                and os.environ.get("GITHUB_EVENT_NAME") == "push", "explicit controller push required")
        publish(os.environ["GITHUB_REPOSITORY"], json.loads(RECORD.read_bytes()))
