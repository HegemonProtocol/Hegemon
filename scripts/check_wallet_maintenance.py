#!/usr/bin/env python3
"""Qualify wallet binaries from a separate, clean v0.12.4-based source checkout.

Run this controller from the reviewed workflow revision. Start the candidate at
BASE, apply exactly the reviewed wallet files, make wallet/src/lib.rs own the
patch version and use wallet::RELEASE_VERSION in both CLI annotations. Future
changes require reviewing the *complete* replacement digest set here first.
No node, tag, publication, signing or launch authority is involved.

    python3 -I -B scripts/check_wallet_maintenance.py source \
        --source ../candidate --source-sha FULL_COMMIT --version 0.12.5
    python3 -I -B scripts/check_wallet_maintenance.py verify \
        --source ../candidate --source-sha FULL_COMMIT --version 0.12.5 \
        --platform linux-x86_64 --archive PATH --sha256 RUN_SUMMARY_SHA256 \
        --extract NEW_DIRECTORY

Check the successful four-platform run at the same controller commit before
using its individual archive hashes. Verification never executes downloaded code.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
# Reuse only controller-owned build hygiene and native format detection.
build = runpy.run_path(str(ROOT / "scripts/build_smzl_candidate.py"))
native = runpy.run_path(str(ROOT / "scripts/package_v0115_release.py"))["base"]
require = build["require"]
sha = build["sha"]
BASE = "590a90a85dd9ce17e547fc1f3f726cc05007cd62"
SOURCE = "bc270d4c3debee26e84856360c83d72320b43252"
TREE = "0af9261d1032ddcc94d9a5616796094469b2703e"
VERSION = "0.12.5"
LOCK_SHA256 = "8f4f4dc1ec04de2f32bf3728f037d2f784880a3b43a7a5027d728d0fb64aaf2d"
LIB = "wallet/src/lib.rs"
VERSION_LINE = b'pub const RELEASE_VERSION: &str = "0.12.4";'
CONTROLS = (
    ".github/workflows/qualify-wallet-maintenance.yml",
    "scripts/check_wallet_maintenance.py",
    "scripts/test_check_wallet_maintenance.py",
    "scripts/build_smzl_candidate.py",
    "scripts/package_v0115_release.py",
    "scripts/package_v011_release.py",
    "scripts/v011_join.py",
)
# Pin the complete scan delta from v0.12.4, including documentation.
# The only allowed lib.rs change is the wallet-local version literal.
# The Lean pilot, its CI and this controller stay outside the candidate.
REVIEWED = {
    ".agent/PRIVATE_SPEND_BLOCK_SCAN_EXECPLAN.md": "845834b1d342613e11189361da9dc771322711eddf04485b24a0ff1adba8d15c",
    "DESIGN.md": "9df2ad13df2e1919d59811ad5db56737fb2b8b109d83c2b05b991a0c3f278bdf",
    "METHODS.md": "4838311716d34f983422c8ce153d4182f253ea7a96554e4d35e8649752e87851",
    "wallet/src/poseidon2_v8_launch_sync.rs": "cce140e119f68d4711482d9c6c7f2374cf2ee34671a6bb91dfa8b35e06cfb203",
    "wallet/src/poseidon2_v8_source_page.rs": "52d3f058fab3ac559966f5f8bb83f642f2151b3435d92ce0cc0b5d19f209c67f",
    "wallet/src/poseidon2_v8_source_page_tests.rs": "6994fcdc269eb89e5925fa768fe13b9579fa9ef8ff6c1a48680ad5319432d119",
    "wallet/src/private_spend.rs": "5bdd4a64c7add2489d53a0249d031521e07b146989fa82eb86cf909cb05550a9",
    "wallet/src/private_spend_tests.rs": "b9a239d95dab8bc337ed0291b4a8991ac7814991bca21a25158f0cf1387d2457"
}
PRODUCTS = ("wallet", "walletd", "private-spend")
RUST = "1.91.1"
COMMANDS = [
    ["cargo", "test", "--locked", "--release", "-p", "wallet", "-p", "walletd"],
    ["cargo", "test", "--locked", "--release", "-p", "wallet", "--lib",
     "solo_recovery_source_proof_spends_child", "--", "--ignored"],
    ["cargo", "build", "--locked", "--release", "-p", "wallet", "--bin", "wallet",
     "--bin", "private-spend", "--no-default-features", "--features", "rpc-client"],
    ["cargo", "build", "--locked", "--release", "-p", "walletd", "--bin", "walletd"],
]


def git(root, *args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=root,
                                   env={**os.environ, "GIT_NO_LAZY_FETCH": "1",
                                        "GIT_OPTIONAL_LOCKS": "0"})


def request(commit, version):
    require(re.fullmatch("[a-f0-9]{40}", commit), "use a full lowercase source SHA")
    require(commit == SOURCE, "unapproved source SHA")
    require(version == VERSION, "expected wallet version " + VERSION)


def inventory(raw):
    tree = {}
    for row in raw.removesuffix(b"\0").split(b"\0"):
        info, raw_name = row.split(b"\t", 1)
        mode, kind, oid = info.decode("ascii").split()
        name = raw_name.decode("utf-8")
        require(kind == "blob" and mode in ("100644", "100755") and name not in tree,
                f"unsupported Git entry {name!r}")
        tree[name] = (mode, oid)
    return tree


def check_delta(base, tip, read, original, version):
    changes = {name for name in base.keys() | tip.keys() if base.get(name) != tip.get(name)}
    extra = changes - REVIEWED.keys() - {LIB}
    require(not extra, f"full release required for {sorted(extra)!r}")
    require(changes == set(REVIEWED) | {LIB}, "incomplete wallet patch")
    require(changes <= tip.keys(), "deletion in wallet patch")
    replacement = f'pub const RELEASE_VERSION: &str = "{version}";'.encode()
    require(original.count(VERSION_LINE) == 1 and
            read(LIB) == original.replace(VERSION_LINE, replacement), "wallet label must be local")
    for name in sorted(changes):
        require(tip[name][0] == "100644" and
                (name not in base or base[name][0] == "100644"), f"mode or deletion at {name}")
        if name != LIB:
            require(sha(read(name)) == REVIEWED[name], f"unreviewed wallet bytes at {name}")


def controller_sha():
    # Only the reviewed scripts and workflow are inputs to the controller.
    # Downloaded archives in the controller checkout do not affect its identity.
    head = git(ROOT, "rev-parse", "HEAD").decode().strip()
    for name in CONTROLS:
        require((ROOT / name).read_bytes() == git(ROOT, "cat-file", "blob", f"{head}:{name}"),
                f"uncommitted controller file {name}")
    return head


def source(root, commit, version):
    request(commit, version)
    require(root != ROOT and ROOT not in root.parents and root not in ROOT.parents,
            "use a separate source checkout")
    require(Path(git(root, "rev-parse", "--show-toplevel").decode().strip()).resolve() == root,
            "wrong repository root")
    require(git(root, "rev-parse", "HEAD").decode().strip() == commit, "source SHA mismatch")
    require(git(root, "rev-parse", "--is-shallow-repository").strip() == b"false", "fetch full history")
    git(root, "merge-base", "--is-ancestor", BASE, commit)
    base, tip = [inventory(git(root, "ls-tree", "-rz", "--full-tree", rev)) for rev in (BASE, commit)]
    check_delta(base, tip, lambda name: git(root, "cat-file", "blob", tip[name][1]),
                git(root, "cat-file", "blob", base[LIB][1]), version)
    require(not git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored"),
            "dirty source checkout including ignored files")
    # Check raw on-disk bytes, independent of Git filters or index flags.
    for name, (mode, oid) in tip.items():
        path = root / name
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and path.resolve(strict=True) == path and
                (os.name == "nt" or bool(info.st_mode & stat.S_IXUSR) == (mode == "100755")),
                f"source file or mode differs at {name}")
        blob = hashlib.sha1(f"blob {info.st_size}\0".encode())
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                blob.update(chunk)
        require(blob.hexdigest() == oid, f"checkout bytes differ at {name}")
    tree = git(root, "rev-parse", f"{commit}^{{tree}}").decode().strip()
    lock = sha((root / "Cargo.lock").read_bytes())
    require(tree == TREE and lock == LOCK_SHA256, "wrong source tree or dependency lock")
    return dict(baseline=BASE, source_sha=commit, source_tree=tree, controller_sha=controller_sha(),
                version=version, cargo_lock_sha256=lock)


def filenames(platform):
    suffix = ".exe" if platform == "windows-x86_64" else ""
    return [product + suffix for product in PRODUCTS]


def encode(identity, platform, binaries):
    names = filenames(platform)
    require(set(binaries) == set(names), "wallet product set differs")
    for raw in binaries.values():
        native.native(raw, platform)
    manifest = dict(schema="hegemon.wallet-maintenance.v1", **identity,
                    platform=platform, target_triple=native.PLATFORMS[platform][0], rust=RUST,
                    commands=COMMANDS, production_authorized=False, publishable=False,
                    products={name: dict(sha256=sha(binaries[name]), size=len(binaries[name]),
                                         version=f"{product} {identity['version']}")
                              for product, name in zip(PRODUCTS, names)})
    files = {**binaries, "manifest.json": (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()}
    files["SHA256SUMS"] = "".join(f"{sha(data)}  {name}\n" for name, data in sorted(files.items())).encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, data in sorted(files.items()):
            item = tarfile.TarInfo(name)
            item.size = len(data)
            item.mode = 0o755 if name in names else 0o644
            archive.addfile(item, io.BytesIO(data))
    return buffer.getvalue(), files


def read_product(path):
    info = build["regular"](path)
    require(0 < info.st_size <= 1024**3, f"unexpected wallet product size at {path}")
    with path.open("rb") as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())), "product replaced during open")
        raw = stream.read(info.st_size + 1)
        require(len(raw) == info.st_size and os.fstat(stream.fileno()).st_mtime_ns == info.st_mtime_ns,
                "product changed during read")
    return raw


def verify(identity, platform, archive_path, expected, extract=None):
    raw = read_product(archive_path)
    require(sha(raw) == expected, "archive SHA-256 differs from the run summary")
    names = filenames(platform)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        members = list(archive)
        require([m.name for m in members] == sorted([*names, "manifest.json", "SHA256SUMS"])
                and all(m.type == tarfile.REGTYPE and 0 < m.size <= len(raw) for m in members),
                "unexpected wallet archive inventory")
        binaries = {name: archive.extractfile(name).read() for name in names}
    canonical, files = encode(identity, platform, binaries)
    require(raw == canonical, "noncanonical archive or manifest mismatch")
    if extract is not None:
        extract.mkdir(mode=0o700)
        for name, data in files.items():
            with (extract / name).open("xb") as out:
                out.write(data)
            if name in names:
                (extract / name).chmod(0o755)
    return json.loads(files["manifest.json"])


def qualify(root, identity, platform, output):
    env = build["build_env"]()
    # Hosted CI fetches only the locked dependencies. The build itself runs offline.
    env.update(CARGO_INCREMENTAL="0", CARGO_ENCODED_RUSTFLAGS=build["source_path_flags"](root, env),
               CARGO_NET_RETRY="10", CARGO_HTTP_TIMEOUT="600")
    rustc = build["output"](["rustc", "-vV"], root, env).decode().splitlines()
    host = native.PLATFORMS[platform][0]
    require(f"host: {host}" in rustc and f"release: {RUST}" in rustc, "wrong native toolchain")
    version = identity["version"]
    with tempfile.TemporaryDirectory(prefix="wallet-qualification-") as temp:
        target = Path(temp).resolve()
        env["CARGO_TARGET_DIR"] = str(target)
        env["HEGEMON_WALLET_CACHE_DIR"] = str(target / "validation")
        env["RUST_TEST_THREADS"] = "1"
        subprocess.run(["cargo", "fetch", "--locked", "--target", host], cwd=root, check=True,
                       env={**env, "CARGO_NET_OFFLINE": "false"})
        for command in COMMANDS:
            if "--ignored" in command:
                proof = subprocess.run(command, cwd=root, check=True, env=env,
                                       stdout=subprocess.PIPE, text=True)
                print(proof.stdout, end="", flush=True)
                require("::solo_recovery_source_proof_spends_child ... ok" in proof.stdout
                        and "test result: ok. 1 passed; 0 failed; 0 ignored;" in proof.stdout,
                        "required two-proof recovery test did not pass")
            else:
                subprocess.run(command, cwd=root, check=True, env=env)
        binaries = {}
        for product, name in zip(PRODUCTS, filenames(platform)):
            path = target / "release" / name
            raw = read_product(path)
            native.native(raw, platform)
            label = build["output"]([str(path), "--version"], target, env).decode().strip()
            require(label == f"{product} {version}" and raw == read_product(path),
                    f"version or bytes differ at {name}")
            binaries[name] = raw
    require(source(root, identity["source_sha"], version) == identity, "source changed during checks")
    data, _ = encode(identity, platform, binaries)
    output.mkdir(mode=0o700)
    path = output / f"hegemon-wallet-{version}-{platform}.tar"
    with path.open("xb") as stream:
        stream.write(data)
    digest = sha(data)
    result = verify(identity, platform, path, digest)
    with path.with_suffix(".tar.sha256").open("xb") as stream:
        stream.write(f"{digest}  {path.name}\n".encode())
    print(f"{digest}  {path.name}", flush=True)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write(f"Wallet qualification only for `{identity['source_sha']}`\n\n"
                          f"    {digest}  {path.name}\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("source", "qualify", "verify"):
        sub = commands.add_parser(name, allow_abbrev=False)
        sub.add_argument("--source", required=True, type=Path)
        sub.add_argument("--source-sha", required=True)
        sub.add_argument("--version", required=True)
        if name != "source":
            sub.add_argument("--platform", choices=native.PLATFORMS, required=True)
        if name == "qualify":
            sub.add_argument("--output-dir", type=Path, required=True)
        if name == "verify":
            sub.add_argument("--archive", type=Path, required=True)
            sub.add_argument("--sha256", required=True)
            sub.add_argument("--extract", type=Path)
    args = parser.parse_args()
    root = args.source.resolve(strict=True)
    identity = source(root, args.source_sha, args.version)
    if args.command == "source":
        result = identity
    elif args.command == "qualify":
        result = qualify(root, identity, args.platform, args.output_dir)
    else:
        result = verify(identity, args.platform, args.archive, args.sha256, args.extract)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
        sys.exit(f"Wallet qualification rejected. {exc}")
