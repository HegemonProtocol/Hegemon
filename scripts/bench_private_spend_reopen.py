#!/usr/bin/env python3
"""Compare no-change PrivateSpend status on fresh copies of one synced test wallet.

Use bench_private_spend_sync.py --init --prepare-only for a disposable fixture.
Then run this script with --release DIR --fixture DIR --before BIN --prepare
to create DIR/synced once. For a comparison replace --prepare with --after BIN
--runs 3. Each round uses both binaries and reverses the order of the prior round.
Only public chain data, executable hashes and measurements are reported.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import time

from bench_private_spend_sync import (
    WINDOW, canonical, check, check_tip, invoke, pinned_rpc, read_fixture, rpc, sha256,
)


UNLOCK = re.compile(
    rb"wallet-progress stage=unlock current=(\d+) target=(\d+) notes=\d+ elapsed_ms=(\d+)\s*"
)


def tree_completions(lines):
    completed = []
    for line in lines:
        match = UNLOCK.fullmatch(line)
        if match:
            current, total, elapsed = map(int, match.groups())
            if current == total and total > 0:
                completed.append({"commitments": total, "elapsed_ms": elapsed})
    return completed


def status(binary, wallet, phrase, network):
    """Keep CLI output private and measure just this child with wait4."""
    cmd = [binary, "--wallet", wallet, "--json", "--passphrase-stdin", *network, "status"]
    with TemporaryFile(dir=wallet.parent) as output:
        start = time.monotonic()
        env = {"PATH": os.defpath,
               "HEGEMON_WALLET_CACHE_DIR": str(wallet.parent.resolve() / "validation-cache")}
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=output,
                              stderr=subprocess.PIPE, env=env) as child:
            child.stdin.write(phrase)
            child.stdin.close()
            completed = tree_completions(child.stderr)
            _, code, usage = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(code)
        wall = time.monotonic() - start
        check(child.returncode == 0, f"status failed (exit {child.returncode})")
        output.seek(0)
        data = json.load(output)
    check(data["schema"] == "hegemon.private-spend.v1" and data["ok"] is True,
          "unexpected status response")
    metrics = dict(wall_s=wall, user_s=usage.ru_utime, system_s=usage.ru_stime,
                   cpu_percent=100 * (usage.ru_utime + usage.ru_stime) / wall,
                   max_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
                   tree_rebuild_count=len(completed), tree_rebuilds=completed)
    return data["result"], metrics


def snapshot(result, target):
    check_tip(result, target)
    balance = result["balance"]
    check_tip(balance, target)
    check(balance["available"] is True and balance["restore_search"] == WINDOW and
          balance["ordinary_available"]["atoms"] == "0" and result["notes"] == [] and
          result["attempts"] == [], "unexpected disposable wallet state")
    # Canonical JSON compares all fields, preserving distinctions such as false vs 0.
    return json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(path):
    info = path.stat()
    return dict(sha256=sha256(path), mtime=info.st_mtime_ns, inode=info.st_ino)


def prepare(args, template, phrase, target, network):
    destination = args.fixture / "synced"
    check(not os.path.lexists(destination), "refusing to replace the synced fixture")
    with TemporaryDirectory(dir=args.fixture) as tmp:
        wallet = Path(tmp) / "work"
        shutil.copyfile(template, wallet)
        result, _ = invoke(args.before, wallet, phrase, "sync", network=network)
        check_tip(result, target)
        canonical(args.port, target)
        # Atomic publication must also refuse a destination created during sync.
        os.link(wallet, destination)


def compare(args, phrase, target, network, counts):
    source = args.fixture / "synced"
    original = fingerprint(source)
    binaries = {"before": args.before, "after": args.after}
    hashes = {key: sha256(path) for key, path in binaries.items()}
    expected = None
    commitments = None
    samples = []
    for i in range(args.runs):
        order = ("before", "after") if i % 2 == 0 else ("after", "before")
        for key in order:
            with TemporaryDirectory(dir=args.fixture) as tmp:
                wallet = Path(tmp) / "work"
                shutil.copyfile(source, wallet)
                initial = fingerprint(wallet)
                check(initial["sha256"] == original["sha256"], "synced fixture changed")
                canonical(args.port, target)
                counts.clear()
                result, metrics = status(binaries[key], wallet, phrase, network)
                current = fingerprint(wallet)
                canonical(args.port, target)
                check(not counts["chain_getBlockActionsRange"] and
                      not counts["chain_getBlockActionsChunk"], "status fetched block bodies")
                check(counts["chain_getBlockHash"] and counts["hegemon_latestBlock"],
                      "status did not query the pinned node")
                trees = metrics["tree_rebuilds"]
                check(trees, "missing completed note tree validation")
                if commitments is None:
                    commitments = trees[0]["commitments"]
                check(all(t["commitments"] == commitments for t in trees),
                      "unequal commitment counts")
                check(key != "after" or len(trees) == 1, "expected one validation on reopen")
                value = snapshot(result, target)
                if expected is None:
                    expected = value
                check(value == expected, "status snapshots differ")
                changed = [field for field in initial if initial[field] != current[field]]
                check(key != "after" or not changed, "candidate rewrote the synced wallet")
                samples.append(dict(round=i + 1, binary=key, rewritten=bool(changed),
                                    changed_fields=changed, rpc_calls=dict(counts), **metrics))
                print(f"{i + 1}/{args.runs} {key} {metrics['wall_s']:.3f}s "
                      f"rebuilds={metrics['tree_rebuild_count']} rewritten={bool(changed)}",
                      file=sys.stderr, flush=True)
    check(original == fingerprint(source), "synced source changed")
    check(all(sha256(path) == hashes[key] for key, path in binaries.items()), "binary changed")
    medians = {key: median(s["wall_s"] for s in samples if s["binary"] == key)
               for key in binaries}
    return dict(binary_sha256=hashes, runs_per_binary=args.runs, median_wall_s=medians,
                speedup=medians["before"] / medians["after"], identical_status=True,
                samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--before", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--after", type=Path, help="candidate for the comparison")
    mode.add_argument("--prepare", action="store_true", help="only sync a new copy using --before")
    parser.add_argument("--runs", type=int, default=3, help="rounds of paired status runs")
    parser.add_argument("--port", type=int, default=9944, help="trusted loopback RPC port")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    os.umask(0o077)
    manifest = args.release / "smzl.json"
    pins = json.loads((args.release / "smzl.pins.json").read_text())
    check(pins["mode"] == "release" and sha256(manifest) == pins["manifest_sha256"],
          "invalid release pins")
    meta, template = read_fixture(args.fixture, manifest)
    check("birthday" not in meta, "expected an offline recovery fixture")
    phrase = (args.fixture / "unlock").read_bytes()
    target = meta["pin"]
    genesis = pins["genesis_hash"]
    check(rpc(args.port, "chain_getBlockHash", 0) == "0x" + genesis, "wrong network")
    canonical(args.port, target)
    report = dict(target=target, manifest_sha256=meta["manifest"], fixture_id=meta["id"])
    with pinned_rpc(args.port, target) as (url, counts):
        network = ["--manifest", manifest, "--genesis", genesis, "--rpc", url]
        if args.prepare:
            prepare(args, template, phrase, target, network)
            report.update(prepared=True, before_sha256=sha256(args.before))
        else:
            report.update(compare(args, phrase, target, network, counts))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"benchmark failed ({type(error).__name__})")
