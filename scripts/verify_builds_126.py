"""Local v0.12.6 existing-network distribution inputs. No publication or launch authority.

Reproduce the payment and package report from the private evidence directory.
The three hosted jobs and the local Apple silicon fallback have separate pins.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

SOURCE = "926bb983aca966fb8704523c9e23b520b677c03b"
TREE = "6e9f1de5463824c8965aeda7e20881b346ce3450"
SOURCE_DIGEST = "5ac327dc9bb2330ef213f7a98a8d89935853f7df1698a3cc31b6c5c45b3ebf86"
CONTROLLER = "3a927f749d95044a9f3f14548d96a02f8a1a9f4b"
READER = "74334ffd9e28f6a302936e31d842a4a31e2e2e969718a74b8bd8558011d70244"
SUBJECT = "2bcfd41355ea33cd36ef43d056db76bab1b12fcb1e7a82ecdcda818126162500"
REPORT = "3af9e1afe952ca55220197894d0707e7e21d77b10ec0b2eeaf37e8e990ab7bdd"
RUN = 52850164098
LOCAL = "macos-arm64"
JOBS = {
    "macos-x86_64": (163605525569, "macos-15-intel"),
    "linux-x86_64": (163605526089, "ubuntu-24.04"),
    "windows-x86_64": (163605526276, "windows-2025"),
    LOCAL: (163605526297, "macos-15"),
}
# Exact retained GitHub API responses used for the offline check.
METADATA = {
    "main": "f53b416e7691c27ddd5a6fa7dc15b43202977be9cdfdfc9a26b7893caf851436",
    "jobs": "3068391c1251975963e6e5d256b0cc5f5d8284456d3d45bf1de0a3d139c3b512",
    "build-archives": "ad22d46341c095603923f3f594b394841cbe911851da467ac7c933e7f6ed2047",
}
# SHA-256 of each canonical relative path -> file SHA-256 map, including
# test transcripts, package bytes, device/compiler records and replay inputs.
BUNDLES = {
    "linux-x86_64": "30e49f8240d1ea12d6b6327cd665d5808fa92a0e733819c031cd1b7d1b84fa1a",
    "macos-x86_64": "fbac869637de9ff794be5657df6698aed874ef5fa809995b93644a4177e43ec6",
    "windows-x86_64": "3469eecf418017abf26271865c0532c3db73233b252e20cc233f7b5ce4d81e11",
    LOCAL: "f13b35f319f1e3b3d810afca35519f1a893f6a2ee68adf3234d40b32017ac2c3",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def read(path, expected=None):
    require(path.resolve() == path and path.is_file(), f"expected regular file {path.name}")
    data = path.read_bytes()
    if expected is not None:
        require(digest(data) == expected, f"changed input {path.name}")
    return data


def inventory(root):
    require(root.resolve() == root and root.is_dir(), "expected original directory")
    files = {}
    for path in root.rglob("*"):
        require(not path.is_symlink(), "linked input")
        if not path.is_dir():
            files[path.relative_to(root).as_posix()] = digest(read(path))
    return files


def check_scripts(root, revision, expected):
    # The later ARM workflow commit is permitted only with the exact original scripts.
    subprocess.run(["git", "--no-replace-objects", "diff", "--exit-code",
                    "--no-ext-diff", "--no-textconv", "--quiet", revision, "--", "scripts"],
                   cwd=root, stdin=subprocess.DEVNULL, check=True, timeout=60)
    require(digest(canonical(inventory(root / "scripts"))) == expected,
            "unreviewed script, configuration or bytecode")


def check_steps(label, steps):
    # The API response pin also covers all step names and their order.
    windows = label == "windows-x86_64"
    skip = {"Build and check the four native release products on " +
            ("Linux or macOS" if windows else "Windows")}
    if label != "linux-x86_64":
        skip.update({"Verify retirement of the pre-mainnet launcher and its historical fixture",
                     "Audit the four Linux binaries and confirm the release guard"})
    require(len(steps) == len({s["name"] for s in steps}) == 21
            and {s["name"] for s in steps if s["conclusion"] == "skipped"} == skip
            and all(s["conclusion"] in ("success", "skipped") for s in steps),
            "missing, failed or incorrectly skipped job step")


def check_jobs(jobs):
    require(len(jobs) == 4 and {j["name"] for j in jobs} ==
            {"Build and test " + label for label in JOBS}, "wrong platform roster")
    for job in jobs:
        label = job["name"].removeprefix("Build and test ")
        job_id, runner = JOBS[label]
        require(job["run_id"] == RUN and job["head_sha"] == CONTROLLER
                and job["run_attempt"] == 1 and job["id"] == job_id
                and job["labels"] == [runner], "wrong job origin")
        if label == LOCAL:
            require(job["conclusion"] == "cancelled", "unexpected ARM provenance")
        else:
            require(job["conclusion"] == "success", "failed hosted build")
            check_steps(label, job["steps"])


def check_archives(work, records):
    names = {f"{kind}-v0126-{label}-1": (label, kind)
             for label in JOBS if label != LOCAL
             for kind in ("tests", "disposable", "unpublished")}
    require(len(records) == len({r["digest"] for r in records}) == 9
            and {r["name"] for r in records} == set(names), "wrong archive roster")
    for item in records:
        label, kind = names[item["name"]]
        require(item["workflow_run"] == {"id": RUN, "head_sha": CONTROLLER},
                "wrong archive origin")
        path = work / "zips" / (str(item["id"]) + ".zip")
        require(path.stat().st_size == item["size_in_bytes"]
                and "sha256:" + digest(read(path)) == item["digest"], "changed hosted ZIP")
        folder = work / "artifacts" / label / kind
        files = inventory(folder)
        files.pop("artifact-info.json")
        with zipfile.ZipFile(path) as archive:
            require(sorted(archive.namelist()) == sorted(files), "ZIP file set differs")
            for name, expected in files.items():
                require(digest(archive.read(name)) == expected, "ZIP content differs")


def check_tests(folder, label):
    windows = label == "windows-x86_64"
    expected = {"restart": [(29 if windows else 41, 0, 0)],
                "network": [(149, 0, 0), (4, 0, 0)],
                "wallet": [(377 if windows else 386, 0, 8), (28, 0, 0), (7 if windows else 8, 0, 0)],
                "walletd": [(19, 0, 0)]}
    for name, counts in expected.items():
        log = read(folder / "tests" / (name + ".log"))
        rows = re.findall(rb"test result: ok\. (\d+) passed; (\d+) failed; (\d+) ignored;", log)
        require([tuple(map(int, r)) for r in rows] == counts and b"test result: FAILED" not in log,
                f"unexpected {label} {name} results")
    host = read(folder / "tests/host.log").decode().splitlines()
    origin = "Local Apple silicon fallback" if label == LOCAL else "Driver " + CONTROLLER
    require(host[0] == f"{origin}, source {SOURCE}, tree {TREE}, platform {label}"
            and "release: 1.91.1" in host, "wrong compiler or host")
    if label == LOCAL:
        data = json.loads(read(folder / "disposable/summary.json"))
        require(data["job"] == {} and data["machine"] == "arm64"
                and "host: aarch64-apple-darwin" in host, "local ARM producer mismatch")


def check_inputs(work, source):
    reader = work / "recheck_v0126.py"
    read(reader, READER)
    check_scripts(work / "controller", CONTROLLER,
                  "58a2a5bf1bdb243e3b45518c51e73c9aa94d9db2dfceed68e1ccf1e0ad79d0da")
    check_scripts(source, SOURCE,
                  "e62ada2e0b7accb7f5b168a83143d673e1bcbf86f43756a0af24f46891758c83")
    records = {key: json.loads(read(work / "successor/records" / f"live-{key}.json", pin))
               for key, pin in METADATA.items()}
    require(records["main"] == {"sha": SOURCE, "tree": TREE}, "wrong product revision")
    check_jobs(records["jobs"])
    check_archives(work, records["build-archives"])
    for label, expected in BUNDLES.items():
        folder = work / "artifacts" / label
        require(digest(canonical(inventory(folder))) == expected, "changed evidence for " + label)
        check_tests(folder, label)
    return reader


def verify(work: Path, source: Path) -> str:
    work, source = work.resolve(strict=True), source.resolve(strict=True)
    reader = check_inputs(work, source)
    env = dict(os.environ, SOURCE_SHA=SOURCE, SOURCE_TREE=TREE, SOURCE_DIGEST=SOURCE_DIGEST,
               CARGO_NET_OFFLINE="true", CARGO_BUILD_JOBS="1")
    with tempfile.TemporaryDirectory(prefix="maintenance-126-") as tmp:
        output = Path(tmp).resolve() / "reproduced"
        subprocess.run([sys.executable, "-IB", str(reader), str(work / "artifacts"), str(output)],
                       cwd=source, env=env, stdin=subprocess.DEVNULL, check=True, timeout=900)
        subject = json.loads(read(output / "subject.json"))
        require(digest(canonical(subject)) == SUBJECT, "different maintenance subject")
        report = read(output / "verification.json", REPORT)
        return digest(report)
