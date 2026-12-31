#!/usr/bin/env python3
"""Check the v0.12.6 maintenance source without running any product code."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASE = "da3923ead3a1496654495909ddb0b590c12aa4e3"
WALLET = "bc270d4c3debee26e84856360c83d72320b43252"
PARENT = "bc5864c5c1b286fa613f6aeb7dce6d0e114eca24"
INTEGRATION = "6d09a1bd277d66adfde55c06adb014e1c70bb2db"
HEAD = "926bb983aca966fb8704523c9e23b520b677c03b"
TREE = "6e9f1de5463824c8965aeda7e20881b346ce3450"
SOURCE_TREE_SHA256 = "5ac327dc9bb2330ef213f7a98a8d89935853f7df1698a3cc31b6c5c45b3ebf86"
LOCK = "8f4f4dc1ec04de2f32bf3728f037d2f784880a3b43a7a5027d728d0fb64aaf2d"
DELTA = "d61b21ae6d860a2bb2965784ec31d81485fd28b4494155cf7440af64cfbddf86"
# Against the last combined release, the last wallet release and main before PR 9.
# Each row pins the old tree, all path / mode / object pairs, path count and additions.
DELTAS = {
    BASE: ("8de6cd992e14538beb0e7c3011369c8d2119e8d5", DELTA, 128, 48),
    WALLET: ("0af9261d1032ddcc94d9a5616796094469b2703e",
             "d4fca7d223bf52b32ce4884d5a3fc62d729f9988920feb5be30817ea10488bbc", 109, 35),
    PARENT: ("e8ff413abdb091a19c8ef3ca50d91de6b875e7f3",
             "82c0b3c429a0b88fc910d1c125d0beee0051b11d0bf4ca1aaead6f2fa11ed9fe", 63, 11),
}
CONFIG = "config/mainnet/0.12/"
PINS = CONFIG + "smzl.pins.json"
NETWORK = CONFIG + "smzl.json"
CONTRACT = CONFIG + "release-candidate.json"
FIXTURE = "release-evidence/v0.12-smzl-8773b738/manifest.json"
INVENTORY = CONFIG + "smzl-build-inputs.sha256"
NATIVE_SHA256 = "7154bbd9cdb9f59caf4fa578d8348362549b585131a7e0b478018d7705bb1d29"
CONTROLS_SHA256 = "9204193393f46faae6edd3db1477f24f8ba3a21df555776ffcc803f12fb13170"
BUILD_SHA256 = "b28fe608dbe957292b7400bb30afce2648721f6d947a8e3339e6340e75779a05"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=root,
                                   stdin=subprocess.DEVNULL, timeout=180,
                                   env={**os.environ, "GIT_NO_LAZY_FETCH": "1",
                                        "GIT_OPTIONAL_LOCKS": "0"})


def workflow_pins():
    return dict(source_sha=HEAD, source_tree=TREE, source_digest=SOURCE_TREE_SHA256)


def check_revision(root):
    require(git(root, "rev-parse", "--is-shallow-repository").strip() == b"false",
            "full candidate history required")
    require(git(root, "show", "-s", "--format=%H %T %P", "HEAD").decode().split() ==
            [HEAD, TREE, PARENT, INTEGRATION], "wrong product, tree or merge parents")
    require(git(root, "rev-parse", INTEGRATION + "^{tree}").decode().strip() == TREE,
            "integrated tree differs")
    require(not git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all"),
            "dirty candidate checkout")


def check_delta(raw, expected, count, additions):
    fields = raw.split(b"\0")
    require(fields.pop() == b"" and len(fields) == 2 * count, "unexpected path count")
    changed = set()
    for row, name in zip(fields[::2], fields[1::2]):
        old, new, _, _, operation = row.decode("ascii").split()
        path = name.decode()
        require(path not in changed and (old, new, operation) in
                ((":100644", "100644", "M"), (":000000", "100644", "A")),
                "duplicate, removal or mode change at " + path)
        require(not path.startswith((".cargo/", "config/mainnet/", "consensus/", "consensus-light-client/",
                                     "circuits/", "protocol/", "state/", "pq-noise/", "zk/",
                                     "release-evidence/v0.12", "scripts/maintenance/", "scripts/v012_"))
                and Path(path).name not in ("Cargo.toml", "Cargo.lock")
                and path not in (".github/workflows/release.yml", "scripts/check_v012_release.py",
                                 "scripts/check_private_spend_launch_authorization.py",
                                 "node/src/native/treasury.rs"), "protected input changed at " + path)
        changed.add(path)
        additions -= operation == "A"
    require(additions == 0 and sha(raw) == expected, "unreviewed maintenance delta")


def check_history(root):
    for base, successor in ((BASE, WALLET), (WALLET, PARENT), (PARENT, HEAD)):
        git(root, "merge-base", "--is-ancestor", base, successor)
        tree, expected, count, additions = DELTAS[base]
        require(git(root, "rev-parse", base + "^{tree}").decode().strip() == tree,
                "wrong release baseline")
        raw = git(root, "diff-tree", "--no-commit-id", "-r", "--raw", "--no-abbrev",
                  "--no-renames", "-z", base, HEAD)
        check_delta(raw, expected, count, additions)


def check_files(root, entries):
    # Match the manifest framing, including bytes hidden by Git index flags.
    tree = hashlib.sha256()
    files = {}
    for row in sorted(entries.removesuffix(b"\0").split(b"\0"), key=lambda r: r.split(b"\t", 1)[1]):
        header, name = row.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split()
        path = root / name.decode()
        info = path.lstat()
        require(kind == "blob" and mode in ("100644", "100755") and stat.S_ISREG(info.st_mode)
                and path.resolve(strict=True) == path
                and (os.name == "nt" or bool(info.st_mode & stat.S_IXUSR) == (mode == "100755")),
                f"file type or mode mismatch at {path}")
        data = path.read_bytes()
        require(hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() == oid,
                f"tracked bytes differ at {path}")
        tree.update(name + b"\0" + f"file:{mode[-3:]}:{len(data)}".encode() + b"\0")
        tree.update(data)
        tree.update(b"\0")
        files[name.decode()] = sha(data)
    return tree.hexdigest(), files


def check_inventory(files, historical, controls):
    prior = {path: digest for digest, path in
             (line.split("  ", 1) for line in historical.decode().splitlines())}
    require(len(prior) == 587 and len(controls) == 67, "historical inventory differs")
    for rows, count, expected in ((controls, 6, CONTROLS_SHA256), (prior, 42, BUILD_SHA256)):
        changes = {name: files[name] for name, old in rows.items() if files[name] != old}
        require(len(changes) == count and
                sha(json.dumps(changes, sort_keys=True, separators=(",", ":")).encode()) == expected,
                "unreviewed control or build input changes")
    # Include new modules from both earlier wallet-only releases as well as this merge.
    names = set(prior) | {name for name in files if name.endswith(".rs")
                          and name.startswith(("node/", "wallet/", "walletd/", "crypto/", "network/"))}
    roster = "".join(f"{files[name]}  {name}\n" for name in sorted(names)).encode()
    require(len(names) == 597 and sha(roster) == NATIVE_SHA256, "native inventory differs")


def check_fixture(read, pins):
    fixture = json.loads(read(FIXTURE))
    rows = fixture["source_inputs"]
    require(fixture["cargo_lock_sha256"] == sha(read("Cargo.lock")) == LOCK
            and fixture["relation_digest"] == pins["relation_digest"]
            and len(rows) == len({item["path"] for item in rows}) == 41
            and rows[-1]["path"] == "Cargo.lock" and len(fixture["cases"]) == 5,
            "proof relation, inputs or dependency lock differ")
    for row in rows:
        data = read(row["path"])
        require(len(data) == row["bytes"] and sha(data) == row["sha256"],
                "proof input differs at " + row["path"])
    artifacts = [fixture["generation_receipt"]]
    for case in fixture["cases"]:
        artifacts.extend((case["statement"], case["proof"]))
    for record in artifacts:
        data = read(str(Path(FIXTURE).parent / record["path"]))
        require(len(data) == record["bytes"] and sha(data) == record["sha256"],
                "retained fixture differs at " + record["path"])


def check_boundaries(read, files):
    require(sha(read(CONTRACT)) == "5266a3cd0aa406ce8aba8bfaf04aa53ef0299a7e2c7d5a836d11ad70324df692",
            "historical release contract differs")
    contract = json.loads(read(CONTRACT))
    pins = json.loads(read(PINS))
    network = json.loads(read(NETWORK))
    registry = json.loads(read(CONFIG + "production-registry.json"))
    require(contract["production_authorized"] is False and contract["approval"] is None and
            registry["review_path"] not in files and
            re.findall(rb"^INDEPENDENT_APPROVAL_SHA256 = (.*)$", read("scripts/check_v012_release.py"),
                       re.M) == [b"None"], "production authority changed")
    require(pins == contract["identity"] == contract["final_identity"] == registry["identity"]
            and pins["mode"] == "release" and pins["network"] == "mainnet" and pins["proof"] == "SMZL"
            and contract["version"] == pins["version"] == "0.12.3"
            and pins["manifest_sha256"] == sha(read(NETWORK))
            and pins["funding_sha256"] == sha(network["funding_address"].encode())
            and pins["genesis_message_sha256"] == network["genesis_message_sha256"]
            and network["genesis_timestamp_ms"] == 1797606000000 and network["pow_bits"] == 0x1903130f,
            "network, genesis or treasury changed")
    for name, var in (("wallet/src/lib.rs", "RELEASE_VERSION"), ("node/src/lib.rs", "NODE_VERSION")):
        require(re.findall(r'^pub const ' + var + r': &str = "([^"]+)";$', read(name).decode(), re.M)
                == ["0.12.6"], "unexpected binary version")
    check_inventory(files, read(INVENTORY), contract["controls"])
    check_fixture(read, pins)
    return pins


def check(root):
    root = Path(root).resolve(strict=True)
    require(root != ROOT and ROOT not in root.parents and root not in ROOT.parents,
            "use a separate candidate checkout")
    require(Path(git(root, "rev-parse", "--show-toplevel").decode().strip()).resolve() == root,
            "candidate repository root required")
    check_revision(root)
    check_history(root)
    digest, files = check_files(root, git(root, "ls-tree", "-rz", "--full-tree", HEAD))
    require(len(files) == 7272 and digest == SOURCE_TREE_SHA256, "wrong complete product tree")
    pins = check_boundaries(lambda name: (root / name).read_bytes(), files)
    check_revision(root)
    return dict(scope="wallet-node-distribution-only", product_version="0.12.6", base=BASE,
                wallet_baseline=WALLET, parent=PARENT, source_head=HEAD, source_index_tree=TREE,
                source_tree_sha256=digest, changed_paths=128, delta_sha256=DELTA, cargo_lock_sha256=LOCK,
                inventory_sha256=NATIVE_SHA256, native_inputs=597, proof_inputs=41, pins=pins,
                production_authorized=False, private_spend_launch_authority=False,
                public_cutover_authorized=False, publishable=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source", type=Path)
    group.add_argument("--workflow-pins", action="store_true")
    args = parser.parse_args()
    try:
        if args.workflow_pins:
            for key, value in workflow_pins().items():
                print(f"{key}={value}")
        else:
            print(json.dumps(check(args.source), sort_keys=True))
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Maintenance scope rejected. {exc}")
