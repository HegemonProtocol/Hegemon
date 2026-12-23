#!/usr/bin/env python3
"""Compare private-spend binaries on one disposable recovery and live canonical prefix.

First use --init to generate the encrypted fixture and pin this node's latest block.
Repeat with the same --fixture and a different --binary. Use --height to restrict
a run to a shorter prefix. To compare birthday restores, use --birthday-from with
the first fixture's directory and a new --fixture. Each binary then recovers the
same connected release backup before timing sync. Use --use-birthday only on
compatible candidates. Keep the fixture and its disposable unlock phrase private.
Only the JSON timing report on stdout is suitable for sharing.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Thread
import time

HOST = "127.0.0.1"
READS = {
    "hegemon_nodeConfig", "hegemon_privateSpendParameters", "hegemon_latestBlock",
    "chain_getBlockHash", "chain_getBlockActionsRange", "chain_getBlockActionsChunk",
}
WINDOW = {"start": 1, "end": 20}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def forward(port, body):
    conn = HTTPConnection(HOST, port, timeout=60)
    try:
        conn.request("POST", "/", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def rpc(port, method, *params):
    body = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params))
    status, raw = forward(port, body)
    data = json.loads(raw)
    check(status == 200 and data.get("result") is not None, f"{method} failed")
    return data["result"]


@contextmanager
def pinned_rpc(port, target):
    counts = Counter()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                return self.send_error(400)
            body = self.rfile.read(size)
            request = json.loads(body)
            if not isinstance(request, dict) or request.get("method") not in READS:
                return self.send_error(403)
            method = request["method"]
            counts[method] += 1
            status, raw = forward(port, body)
            # Sync only consumes the height and hash of latestBlock. Never
            # modify any body, hash, range, chunk or authority response.
            if method == "hegemon_latestBlock" and status == 200:
                reply = json.loads(raw)
                if "result" in reply:
                    reply["result"].update(target)
                    raw = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer((HOST, 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://{HOST}:{server.server_port}", counts
        finally:
            server.shutdown()
            thread.join()


def invoke(binary, wallet, phrase, command, *args, network=(), workers=None):
    cmd = [binary, "--wallet", wallet, "--json", "--passphrase-stdin", *network, command, *args]
    # Never write a disposable validation record to the user's account cache.
    env = {"PATH": os.defpath,
           "HEGEMON_WALLET_CACHE_DIR": str(wallet.parent.resolve() / "validation-cache")}
    if workers is not None:
        env["HEGEMON_WALLET_SCAN_WORKERS"] = str(workers)
    lines = {"bootstrap-new": 2, "bootstrap-recover": 3}.get(command, 1)
    with TemporaryFile(dir=wallet.parent) as output:
        started = time.monotonic()
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=output,
                              stderr=subprocess.PIPE, env=env) as process:
            process.stdin.write(phrase * lines)
            process.stdin.close()
            last = 0
            for line in process.stderr:
                match = re.fullmatch(
                    rb"wallet-progress stage=(sync|done) current=(\d+) target=(\d+) "
                    rb"notes=\d+ elapsed_ms=(\d+)\s*", line,
                )
                if match:
                    stage, height, target, ms = match.groups()
                    if int(height) >= last + 100 or stage == b"done":
                        last = int(height)
                        print(f"{command} {last}/{int(target)} {int(ms)} ms", file=sys.stderr, flush=True)
            # wait4 measures this CLI process alone. RUSAGE_CHILDREN would
            # conflate high-water marks of successive commands.
            _, status, usage = os.wait4(process.pid, 0)
            process.returncode = os.waitstatus_to_exitcode(status)
        wall = time.monotonic() - started
        output.seek(0)
        try:
            data = json.load(output)
        except json.JSONDecodeError:
            raise RuntimeError(f"{command} returned no valid JSON (exit {process.returncode})") from None
    check(process.returncode == 0 and data["schema"] == "hegemon.private-spend.v1" and data["ok"],
          f"{command} failed ({process.returncode}, {data.get('error', {}).get('code')})")
    cpu = usage.ru_utime + usage.ru_stime
    return data["result"], dict(wall_s=wall, user_s=usage.ru_utime, system_s=usage.ru_stime,
                                 cpu_percent=100 * cpu / wall,
                                 max_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024))


def canonical(port, *tips):
    for tip in tips:
        check(rpc(port, "chain_getBlockHash", tip["height"]) == tip["hash"], "prefix changed")


def prefix(port, pin, height):
    if height is None:
        return pin
    check(0 < height <= pin["height"], "outside fixture prefix")
    return dict(height=height, hash=rpc(port, "chain_getBlockHash", height))


def check_tip(result, target):
    check(result["synced_height"] == target["height"] and
          "0x" + result["synced_hash"] == target["hash"], "unexpected wallet tip")


def restore(binary, source, wallet, phrase, checkpoint=None, network=(), workers=None):
    options = ["--use-birthday"] if checkpoint is not None else []
    result, metrics = invoke(binary, wallet, phrase, "bootstrap-recover", "--source", source,
                             *options, network=network if options else (), workers=workers)
    check(result["recovered_same_keys"] and result["restore_search"] == WINDOW,
          "unexpected recovery fixture")
    if checkpoint is None:
        check(result["requires_network_rescan"], "expected a full rescan")
    else:
        check(result["restore_checkpoint_height"] == checkpoint, "birthday checkpoint mismatch")
    metrics["restore_checkpoint_height"] = result.get("restore_checkpoint_height")
    return result["address"], metrics


def read_fixture(directory, manifest):
    check(directory.stat().st_mode & 0o077 == 0 and directory.stat().st_uid == os.getuid(),
          "fixture must be private")
    meta = json.loads((directory / "fixture.json").read_text())
    name = "backup" if "birthday" in meta else "unsynced"
    template = directory / name
    check(sha256(template) == meta["template"] and sha256(manifest) == meta["manifest"],
          "fixture changed")
    return meta, template


def initialize(args, release, manifest, network):
    d = args.fixture
    d.mkdir(mode=0o700)
    phrase = secrets.token_hex(32).encode() + b"\n"
    meta = dict(manifest=sha256(manifest), id=secrets.token_hex(8), release_sha256=sha256(release))
    if args.birthday_from:
        ref, _ = read_fixture(args.birthday_from, manifest)
        pin = ref["pin"]
        birthday = prefix(args.port, pin, args.birth_height)
        canonical(args.port, pin, birthday)
        template = d / "backup"
        with pinned_rpc(args.port, birthday) as (url, _):
            for command in ("new", "status"):
                result, _ = invoke(release, template, phrase, command, network=[*network, "--rpc", url])
                check_tip(result, birthday)
            check(result["balance"]["birthday_height"] == birthday["height"], "missing birthday")
        canonical(args.port, pin, birthday)
        meta.update(birthday=birthday)
    else:
        template = d / "unsynced"
        with TemporaryDirectory(dir=d) as tmp:
            source = Path(tmp) / "source"
            new, _ = invoke(release, source, phrase, "bootstrap-new")
            address, _ = restore(release, source, template, phrase)
            check(address == new["address"], "recovered keys differ")
        tip = rpc(args.port, "hegemon_latestBlock")
        pin = dict(height=tip["height"], hash=tip["hash"])
    (d / "unlock").write_bytes(phrase)
    meta.update(pin=pin, template=sha256(template))
    (d / "fixture.json").write_text(json.dumps(meta))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True,
                        help="directory with private-spend, smzl.json and smzl.pins.json")
    parser.add_argument("--fixture", type=Path, required=True, help="private benchmark-only directory")
    setup = parser.add_mutually_exclusive_group()
    setup.add_argument("--init", action="store_true", help="generate a fresh recovery and pin the tip")
    setup.add_argument("--birthday-from", type=Path, help="create a connected backup using this prior fixture's pin")
    parser.add_argument("--birth-height", type=int, help="earlier birthday for --birthday-from")
    parser.add_argument("--use-birthday", action="store_true", help="opt in on candidate bootstrap-recover")
    parser.add_argument("--prepare-only", action="store_true", help="omit the timed benchmark")
    parser.add_argument("--binary", type=Path, help="defaults to the release binary")
    parser.add_argument("--workers", type=int, choices=range(1, 9))
    parser.add_argument("--height", type=int, help="shorter test prefix")
    parser.add_argument("--port", type=int, default=9944, help="trusted loopback RPC")
    a = parser.parse_args()
    if a.birth_height is not None and not a.birthday_from:
        parser.error("--birth-height requires --birthday-from")
    os.umask(0o077)
    release = a.release / "private-spend"
    binary = a.binary or release
    manifest = a.release / "smzl.json"
    pins = json.loads((a.release / "smzl.pins.json").read_text())
    check(pins["mode"] == "release" and sha256(manifest) == pins["manifest_sha256"], "invalid release pins")
    genesis = pins["genesis_hash"]
    check(rpc(a.port, "chain_getBlockHash", 0) == "0x" + genesis, "wrong network")
    network = ["--manifest", manifest, "--genesis", genesis]
    if a.init or a.birthday_from:
        initialize(a, release, manifest, network)
    meta, template = read_fixture(a.fixture, manifest)
    if a.use_birthday and "birthday" not in meta:
        parser.error("--use-birthday requires a connected backup fixture")
    target = prefix(a.port, meta["pin"], a.height)
    if a.use_birthday and target["height"] < meta["birthday"]["height"]:
        parser.error("--height must include the birthday checkpoint")
    canonical(a.port, meta["pin"], target)
    report = dict(target=target, fixture_id=meta["id"], binary_sha256=sha256(binary),
                  manifest_sha256=meta["manifest"], workers=a.workers, restore_search=WINDOW,
                  source_birthday=meta.get("birthday"), use_birthday=a.use_birthday)
    if a.prepare_only:
        print(json.dumps(report, indent=2))
        return
    print(json.dumps(report), file=sys.stderr, flush=True)
    with TemporaryDirectory(dir=a.fixture) as tmp, pinned_rpc(a.port, target) as (url, counts):
        wallet = Path(tmp) / "scan"
        phrase = (a.fixture / "unlock").read_bytes()
        network.extend(["--rpc", url])
        if "birthday" in meta:
            checkpoint = meta["birthday"]["height"] if a.use_birthday else None
            _, metrics = restore(binary, template, wallet, phrase, checkpoint, network, a.workers)
            metrics["rpc_calls"] = dict(counts)
            report["bootstrap_recover"] = metrics
            print("bootstrap-recover", json.dumps(metrics), file=sys.stderr, flush=True)
        else:
            shutil.copyfile(template, wallet)
        with wallet.open("rb") as stream:
            report["recovered_file_version"] = int.from_bytes(stream.read(4), "little")
        for command in ("sync", "status"):
            counts.clear()
            result, metrics = invoke(binary, wallet, phrase, command, network=network, workers=a.workers)
            check_tip(result, target)
            if command == "status":
                balance = result["balance"]
                check_tip(balance, target)
                check(balance["available"] and balance["restore_search"] == WINDOW and
                      balance["ordinary_available"]["atoms"] == "0" and
                      not result["notes"] and not result["attempts"], "unexpected recovery result")
                report["restored_birthday_height"] = balance["birthday_height"]
            metrics["rpc_calls"] = dict(counts)
            report[command] = metrics
            print(command, json.dumps(metrics), file=sys.stderr, flush=True)
    canonical(a.port, meta["pin"], target)
    check(sha256(binary) == report["binary_sha256"], "binary changed during benchmark")
    check(sha256(template) == meta["template"], "source changed during benchmark")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
