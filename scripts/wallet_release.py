#!/usr/bin/env python3
"""Route reviewed wallet drafts separately from v* node releases. See METHODS.md."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_wallet_maintenance as gate

require = gate.require
REPO = "HegemonProtocol/Hegemon"
WORKFLOW = ".github/workflows/qualify-wallet-maintenance.yml"
# Keep the published SHA256SUMS order.
RUNNERS = {"linux-x86_64": "ubuntu-24.04", "windows-x86_64": "windows-2025",
           "macos-arm64": "macos-15", "macos-x86_64": "macos-15-intel"}


def wallet_tag(version):
    require(re.fullmatch(r"0\.12\.([2-9]|[1-9][0-9]+)", version), "invalid wallet patch version")
    return "wallet-v" + version


def source_identity(source):
    # The historical dispatch template alone cannot authorize a publication.
    require(all(hasattr(gate, key) for key in ("SOURCE", "TREE", "VERSION", "LOCK_SHA256")),
            "use a reviewed, source-pinned qualification controller")
    require(all(re.fullmatch(r"(wallet|walletd)/(src|tests)/[\w/-]+\.rs|"
                             r"(wallet|walletd)/README\.md|DESIGN\.md|METHODS\.md|\.agent/[\w-]+\.md",
                             path) for path in gate.REVIEWED), "full release required")
    identity = gate.source(source.resolve(strict=True), gate.SOURCE, gate.VERSION)
    require(Path(__file__).read_bytes() == gate.git(gate.ROOT, "cat-file", "blob",
            identity["controller_sha"] + ":scripts/wallet_release.py"), "uncommitted publisher")
    return identity


def api(path, data=None):
    command = ["gh", "api", "--hostname", "github.com", "--method",
               "GET" if data is None else "PATCH", f"repos/{REPO}/{path}"]
    if data is not None:
        command += ["--input", "-"]
    raw = subprocess.check_output(command, input=None if data is None else json.dumps(data).encode(),
                                  timeout=120)
    return raw.decode("utf-8-sig", errors="replace") if path.endswith("/logs") else json.loads(raw)


def verified_assets(identity, run_id, assets):
    controller = identity["controller_sha"]
    path = f"actions/runs/{run_id}"
    run = api(path)
    require(run["id"] == run_id and run["path"] == WORKFLOW and
            run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO and
            run["event"] in ("push", "workflow_dispatch") and run["head_sha"] == controller and
            run["status"] == "completed" and run["conclusion"] == "success",
            "expected successful wallet qualification at this controller commit")
    jobs = api(path + "/jobs?per_page=100")["jobs"]
    hosts = {f"qualify ({platform}, {runner})": platform for platform, runner in RUNNERS.items()}
    require(sorted(job["name"] for job in jobs) == sorted(["classify", *hosts]) and
            all(job["run_id"] == run_id and job["head_sha"] == controller and
                job["status"] == "completed" and job["conclusion"] == "success" for job in jobs),
            "incomplete or mismatched wallet qualification matrix")
    by_name = {job["name"]: job["id"] for job in jobs}
    files = {}
    sums = b""
    for job, platform in hosts.items():
        name = f"hegemon-wallet-{identity['version']}-{platform}.tar"
        log = api(f"actions/jobs/{by_name[job]}/logs")
        matches = re.findall(r"(?m)(?<!\S)([0-9a-f]{64})  " + re.escape(name) + r"\r?$", log)
        require(len(matches) == 1, f"missing or ambiguous job digest for {name}")
        digest = matches[0]
        # Rebuild the canonical archive and manifest without executing any product.
        gate.verify(identity, platform, assets / name, digest)
        line = f"{digest}  {name}\n".encode()
        files[name] = digest
        files[name + ".sha256"] = gate.sha(line)
        sums += line
    files["SHA256SUMS"] = gate.sha(sums)
    require({file.name for file in assets.iterdir()} == files.keys(), "unexpected asset inventory")
    for name in files:
        if not name.endswith(".tar"):
            require(gate.sha(gate.read_product(assets / name)) == files[name], "bad checksum " + name)
    return files


def verify_downloads(tag, files):
    # Read the public URLs without sending the operator's GitHub credentials.
    for name, digest in files.items():
        url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
        raw = subprocess.check_output(["curl", "-q", "--fail", "--silent", "--show-error",
                                       "--location", "--proto", "=https", "--proto-redir", "=https",
                                       "--max-time", "240", url], timeout=250)
        require(gate.sha(raw) == digest, f"public download differs at {name}")


def release(identity, run_id, draft_id, assets, title, notes, publish=None):
    version, target = identity["version"], identity["source_sha"]
    tag = wallet_tag(version)
    require(publish is None or publish == tag, "confirm the exact wallet tag")
    prefix = "Hegemon Wallet v" + version
    require(run_id > 0 and draft_id > 0 and notes.strip() and
            (title == prefix or title.startswith(prefix + " ")), "expected a reviewed wallet draft")
    require(f"/releases/download/v{version}/" not in notes, "use the wallet tag in download links")
    files = verified_assets(identity, run_id, assets)
    path = f"releases/{draft_id}"

    def check_release(item, draft):
        require(item["id"] == draft_id and item["draft"] is draft and item["prerelease"] is False and
                item["target_commitish"] == target and item["tag_name"] == tag and item["name"] == title
                and item["body"].replace("\r\n", "\n").rstrip() == notes.rstrip(),
                "wrong wallet draft, target, notes or publication state")
        uploaded = item["assets"]
        require(len(uploaded) == len(files) and
                {a["name"]: a["digest"] for a in uploaded} == {k: "sha256:" + v for k, v in files.items()}
                and all(a["state"] == "uploaded" and a["size"] == (assets / a["name"]).stat().st_size
                        for a in uploaded),
                "unexpected, missing or changed assets")

    def refs(name):
        return [ref["object"] for ref in api("git/matching-refs/tags/" + name)
                if ref["ref"] == "refs/tags/" + name]

    def latest_node():
        item = api("releases/latest")
        require(item["tag_name"].startswith("v"), "unexpected Latest release")
        return item["id"], item["tag_name"], item["target_commitish"]

    latest = latest_node()
    require(not refs("v" + version) and not refs(tag), "version already tagged")
    check_release(api(path), True)
    if publish is None:
        print(f"Verified {tag} draft {draft_id} at {target}. No changes made.")
        return
    # No create, retag, retry or fallback. Reconcile uncertain responses before proceeding.
    api(path, {"draft": False, "prerelease": False, "make_latest": "false",
               "tag_name": tag, "target_commitish": target})
    check_release(api(path), False)
    found = refs(tag)
    require(len(found) == 1 and found[0]["type"] == "commit" and found[0]["sha"] == target
            and latest_node() == latest, "check published tag and Latest immediately")
    verify_downloads(tag, files)
    print(f"Verified https://github.com/{REPO}/releases/tag/{tag} at {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tag").add_argument("version")
    check = commands.add_parser("check", allow_abbrev=False)
    for flag in ("source", "assets", "notes"):
        check.add_argument("--" + flag, type=Path, required=True)
    for flag in ("run-id", "draft-id"):
        check.add_argument("--" + flag, type=int, required=True)
    check.add_argument("--title", required=True)
    check.add_argument("--publish", metavar="APPROVED_WALLET_TAG")
    args = parser.parse_args()
    if args.command == "tag":
        print(wallet_tag(args.version))
        return
    require(not os.getenv("GITHUB_ACTIONS"), "draft verification and publication are operator-only")
    release(source_identity(args.source), args.run_id, args.draft_id, args.assets,
            args.title, args.notes.read_text(encoding="utf-8"), args.publish)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError) as exc:
        sys.exit(f"Wallet release check failed. Inspect remote state before retrying. {exc}")
