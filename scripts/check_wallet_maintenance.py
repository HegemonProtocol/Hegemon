#!/usr/bin/env python3
"""Qualify wallet binaries from a separate, clean v0.12.3-based source checkout.

Run this controller from the reviewed workflow revision. Start the candidate at
BASE, apply exactly the reviewed wallet files, make wallet/src/lib.rs own the
patch version and use wallet::RELEASE_VERSION in both CLI annotations. Future
changes require reviewing the *complete* replacement digest set here first.
No node, tag, publication, signing or launch authority is involved.

    python3 -I -B scripts/check_wallet_maintenance.py source \
        --source ../candidate --source-sha FULL_COMMIT --version 0.12.4
    python3 -I -B scripts/check_wallet_maintenance.py verify \
        --source ../candidate --source-sha FULL_COMMIT --version 0.12.4 \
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
BASE = "da3923ead3a1496654495909ddb0b590c12aa4e3"
SOURCE = "590a90a85dd9ce17e547fc1f3f726cc05007cd62"
TREE = "5c0ada8d72ca5b56bb4ee43b1b22565c069894e9"
VERSION = "0.12.4"
LOCK_SHA256 = "8f4f4dc1ec04de2f32bf3728f037d2f784880a3b43a7a5027d728d0fb64aaf2d"
LIB = "wallet/src/lib.rs"
VERSION_LINE = b"pub use protocol_versioning::RELEASE_VERSION;"
CONTROLS = (
    ".github/workflows/qualify-wallet-maintenance.yml",
    "scripts/check_wallet_maintenance.py",
    "scripts/test_check_wallet_maintenance.py",
    "scripts/build_smzl_candidate.py",
    "scripts/package_v0115_release.py",
    "scripts/package_v011_release.py",
    "scripts/v011_join.py",
)
# Pin every changed file against v0.12.3, including non-executable docs
# and the three benchmark helpers. The controller never runs those helpers.
# lib.rs permits only the one-line wallet-local version change below.
REVIEWED = {
    ".agent/V0124_WALLET_SYNC_EXECPLAN.md": "71da3a5410abcae06a92c34c9f164a7127f2480d17d50ffe6af3a916284b24d8",
    "DESIGN.md": "7d2abf0036f56a25b14eb3b4cb1111fbec495d2d0525de01599a842e87f1c3bc",
    "METHODS.md": "ecd2828322f0f2753dbfd7d4d271c13c2a2f230d67376f769fd9c54eea27d186",
    "scripts/bench_private_spend_checkpoint.py": "08308a43c5c91bcd6a89fd0b9bab08f713e2f19a3b161d1627716111cee1a310",
    "scripts/bench_private_spend_reopen.py": "9300e3169e131101293b73325c00d9ec4347fcdff2f1236f93edcfb8f44bc439",
    "scripts/bench_private_spend_sync.py": "5afc189546b4556c11a355fb43ea7bdf6e94f49ee27fd1c7fb6be3fd7ca78411",
    "wallet/README.md": "90c93b0b3e4ec963b7623d7d46b449344f858207501553036130208344b9be60",
    "wallet/benchmarks/v0.12.4-checkpoint.md": "d539634f509f3a3bd15b6d2ce78fab5a9d0b73264d160c87a39c9958929b9e81",
    "wallet/benchmarks/v0.12.4-reopen.md": "1e21635ec69102777a45299df9514b92108c22ad09e0e121aa2a2d2a7bfbd3ae",
    "wallet/benchmarks/v0.12.4-sync.md": "08777dd6775f4ad1401fc7fc4df47936ca8b4021d93ddfcd83234c20853aacd5",
    "wallet/src/asset_recovery_store.rs": "c3fd8e96c62dd34c5f8f6321b24da8658089f6363ffe8444fadf9c7623d60fc4",
    "wallet/src/asset_spend_store.rs": "b569097f1fe01f913b6ee841f245871da829b4c73b8a39d7959401a91e4c6a8f",
    "wallet/src/async_sync.rs": "6c3c8982c33968eab534af692499b4a7e14f811f6ae11308878522e789c6488e",
    "wallet/src/async_sync/birthday_tests.rs": "73346f36daa0d361e83e0b359c03edd782800727320da07eadc8223a2b00cfd9",
    "wallet/src/bin/private_spend.rs": "535903de67b20b2530a3dee335815e3d8601a39f221491d8341425348247e334",
    "wallet/src/bin/wallet.rs": "c4c7d5f1aebee700ef719930e68ec013e356d9b850654d15f8ec575ea27e1ba9",
    "wallet/src/node_rpc.rs": "7f6b904be2e6f99c2e4ac3c267eb205d1308799466d2df9d99d3fd012795afc9",
    "wallet/src/node_rpc/block_sync.rs": "05bce64578c0fc37df16c880bb941fc2c8526d8c87ee671e4af796a154b678ea",
    "wallet/src/poseidon2_v8_launch_sync.rs": "0a69d3eaee5d380d8f6ea14455af2eed3e9501c700b4054d1d4192222ec8eab8",
    "wallet/src/poseidon2_v8_multisig.rs": "e02ce75b5f4ab5c368a8ebc212660477f4508c7c43dea5a1009fb9c541f8b3eb",
    "wallet/src/poseidon2_v8_source_page.rs": "3b56f710ad72d5a4f618d91510b1fa53d84ea5ea87c5353b35fc6afbd2d9ef76",
    "wallet/src/poseidon2_v8_source_page_tests.rs": "a59b59fdf776d38c6502525029fb22b5b827f295977a345f1e378ad86fb0fc4f",
    "wallet/src/poseidon2_v8_sync.rs": "dac0fdd5c3a45f5cfd0cb07ecba379cb388d837f5b81548bfbc004d2235f6b76",
    "wallet/src/private_spend.rs": "491b3a5ddc12182d4056b4ea0d4898a4d9ae516ed3f6f0ec40935a253ea0f96a",
    "wallet/src/private_spend_journal.rs": "1ae152ff6f77b3a486c07f20af4f6d4136a4336ebaa749b7f31c4ecc7a687f8e",
    "wallet/src/store.rs": "80cbe2d557f85f6680efc9be61cd838135dbeff1f51747bbcd10eb92d87d23a6",
    "wallet/src/store/private_spend_birthday.rs": "4e1ddb646661122762dc52b50c12fbad8f7ed461576757c5830fff2042d825fc",
    "wallet/src/store/private_spend_page.rs": "90cb08d133283ef96bb0215877ffe33a2c665a3cd600c88e5f9efa345c203321",
    "wallet/src/store/solo_recovery.rs": "1fa3989240a51d7fe29995a9add9e14cd0a54d5c7e0dd99d076c581d710abf23",
    "wallet/src/store/validation_checkpoint.rs": "33d7172abf9b5809773fafe74dda39b8562602323d1f89ccec704fb6a11262b1"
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
