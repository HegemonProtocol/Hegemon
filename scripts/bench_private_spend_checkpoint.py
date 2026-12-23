#!/usr/bin/env python3
"""Compare PrivateSpend status with empty caches and a cross-process checkpoint.

Use an offline recovery fixture already synced by bench_private_spend_reopen.py.
Each round alternates the baseline and the candidate pair. Only the candidate
pair shares its wallet copy and private cache. --single-worker adds one separate
full validation after all rounds. No filesystem or OS page cache is flushed.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import time

from bench_private_spend_reopen import fingerprint, snapshot, tree_completions
from bench_private_spend_sync import canonical, check, pinned_rpc, read_fixture, rpc, sha256


HIT = b"wallet-progress stage=checkpoint current=1 target=1 notes=0 elapsed_ms=0"


def progress(lines):
    """Retain only counts and timings from the CLI's numeric progress protocol."""
    hits = 0
    trees = []
    for line in lines:
        if line.rstrip(b"\r\n") == HIT:
            hits += 1
        else:
            trees.extend(tree_completions((line,)))
    return hits, trees


def check_progress(hits, trees, expect_hit):
    if expect_hit:
        check(hits == 1 and not trees, "expected one checkpoint hit and no completed tree")
    else:
        check(hits == 0 and len(trees) == 1, "expected one full validation and no checkpoint hit")


def status(binary, wallet, cache, workers, phrase, network, expect_hit):
    cmd = [binary, "--wallet", wallet, "--json", "--passphrase-stdin", *network, "status"]
    env = {"PATH": os.defpath, "HEGEMON_WALLET_CACHE_DIR": str(cache),
           "HEGEMON_WALLET_SCAN_WORKERS": str(workers)}
    with TemporaryFile(dir=wallet.parent) as output:
        start = time.monotonic()
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=output,
                              stderr=subprocess.PIPE, env=env) as child:
            child.stdin.write(phrase)
            child.stdin.close()
            hits, trees = progress(child.stderr)
            _, code, usage = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(code)
        wall = time.monotonic() - start
        check(child.returncode == 0, f"status failed (exit {child.returncode})")
        output.seek(0)
        data = json.load(output)
    check(data["schema"] == "hegemon.private-spend.v1" and data["ok"] is True,
          "unexpected status response")
    check_progress(hits, trees, expect_hit)
    cpu = usage.ru_utime + usage.ru_stime
    return data["result"], dict(
        wall_s=wall, user_s=usage.ru_utime, system_s=usage.ru_stime, cpu_s=cpu,
        cpu_percent=100 * cpu / wall,
        max_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
        checkpoint_hits=hits, tree_rebuild_count=len(trees), tree_rebuilds=trees,
    )


def groups(rounds, single_worker):
    baseline = ("before", 4, ("before_fresh",))
    candidate = ("after", 4, ("after_fresh", "after_hit"))
    for i in range(rounds):
        for group in ((baseline, candidate) if i % 2 == 0 else (candidate, baseline)):
            yield i + 1, *group
    if single_worker:
        yield 1, "after", 1, ("after_single",)


def compare(args, target, phrase, network, counts):
    source = args.fixture / "synced"
    original = fingerprint(source)
    binaries = {"before": args.before, "after": args.after}
    hashes = {key: sha256(path) for key, path in binaries.items()}
    samples = []
    expected_status = expected_counts = commitments = None
    for number, key, workers, phases in groups(args.runs, args.single_worker):
        with TemporaryDirectory(dir=args.fixture) as tmp:
            root = Path(tmp).resolve()
            cache = root / "cache"
            cache.mkdir(mode=0o700)
            wallet = root / "work"
            shutil.copyfile(source, wallet)
            initial = fingerprint(wallet)
            check(initial["sha256"] == original["sha256"], "synced fixture changed")
            for phase in phases:
                canonical(args.port, target)
                counts.clear()
                result, metrics = status(binaries[key], wallet, cache, workers, phrase,
                                         network, phase == "after_hit")
                canonical(args.port, target)
                check(initial == fingerprint(wallet), "status rewrote the synced wallet")
                check(not counts["chain_getBlockActionsRange"] and
                      not counts["chain_getBlockActionsChunk"], "status fetched block bodies")
                check(counts["chain_getBlockHash"] and counts["hegemon_latestBlock"],
                      "status did not query the pinned node")
                value = snapshot(result, target)
                if expected_status is None:
                    expected_status = value
                    expected_counts = dict(counts)
                check(value == expected_status, "status snapshots differ")
                check(dict(counts) == expected_counts, "RPC counts differ")
                for tree in metrics["tree_rebuilds"]:
                    if commitments is None:
                        commitments = tree["commitments"]
                    check(tree["commitments"] == commitments, "unequal commitment counts")
                samples.append(dict(round=number, binary=key, phase=phase, workers=workers,
                                    rewritten=False, rpc_calls=dict(counts), **metrics))
                print(f"round {number} {phase} {metrics['wall_s']:.3f}s",
                      file=sys.stderr, flush=True)
    check(original == fingerprint(source), "synced source changed")
    check(all(sha256(path) == hashes[key] for key, path in binaries.items()), "binary changed")
    medians = {}
    for phase in dict.fromkeys(s["phase"] for s in samples):
        rows = [s for s in samples if s["phase"] == phase]
        medians[phase] = {field: median(s[field] for s in rows)
                          for field in ("wall_s", "cpu_s", "cpu_percent", "max_rss_bytes")}
    speedup = {key: medians["before_fresh"]["wall_s"] / data["wall_s"]
               for key, data in medians.items() if key != "before_fresh"}
    return dict(binary_sha256=hashes, rounds=args.runs, commitments=commitments,
                identical_status=True, medians=medians, speedup_vs_before=speedup, samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--before", type=Path, required=True, help="baseline with one validation")
    parser.add_argument("--after", type=Path, required=True, help="checkpoint candidate")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--single-worker", action="store_true", help="add one fresh single-worker control")
    parser.add_argument("--port", type=int, default=9944, help="trusted loopback RPC port")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    os.umask(0o077)
    manifest = args.release / "smzl.json"
    pins = json.loads((args.release / "smzl.pins.json").read_text())
    check(pins["mode"] == "release" and sha256(manifest) == pins["manifest_sha256"],
          "invalid release pins")
    meta, _ = read_fixture(args.fixture, manifest)
    check("birthday" not in meta, "expected an offline recovery fixture")
    phrase = (args.fixture / "unlock").read_bytes()
    target = meta["pin"]
    genesis = pins["genesis_hash"]
    check(rpc(args.port, "chain_getBlockHash", 0) == "0x" + genesis, "wrong network")
    with pinned_rpc(args.port, target) as (url, counts):
        network = ["--manifest", manifest, "--genesis", genesis, "--rpc", url]
        report = compare(args, target, phrase, network, counts)
    report.update(target=target, manifest_sha256=meta["manifest"], fixture_id=meta["id"])
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"benchmark failed ({type(error).__name__})")
