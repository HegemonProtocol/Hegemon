#!/usr/bin/env python3
"""Run v0.12.6's disposable Development payment fixtures on one native CI host.

From the clean, pinned candidate checkout after cargo fetch --locked, run
python3 -I -B ../controller/scripts/paid.py with SOURCE_SHA, SOURCE_TREE,
PLATFORM, NATIVE_TRIPLE and CARGO_NET_OFFLINE=true. Upload only target/paid/.
The two unshipped test executables stay in target/paid-binaries/. This is
test evidence only. It grants no release, custody or deployment authority.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path.cwd().resolve()
TARGET = ROOT / "target"
BUILD = ["cargo", "test", "--release", "--offline", "--locked", "-p", "hegemon-node",
         "--lib", "--no-default-features", "--features", "solo-payout-rehearsal",
         "--no-run", "--message-format=json-render-diagnostics"]
RUST = "1.91.1"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(*args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "--no-replace-objects", "-c", "core.fsmonitor=false", *args],
        cwd=ROOT, stdin=subprocess.DEVNULL, timeout=120,
        env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0"))


def check_source():
    pins = [os.environ["SOURCE_SHA"], os.environ["SOURCE_TREE"]]
    require(all(re.fullmatch("[0-9a-f]{40}", s) for s in pins)
            and git("rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines() == pins,
            "checkout does not match candidate commit and tree")
    require(not git("status", "--porcelain", "--untracked-files=all"),
            "candidate checkout must be clean")
    return dict(source_head=pins[0], source_index_tree=pins[1])


def test_copy(tree, revision, which, payments):
    # Copy only the pinned Git blobs, ignoring all caches and build products.
    # Check bytes even on Windows, where a clean index can hide CRLF conversion.
    tree.mkdir(mode=0o700)
    for item in git("ls-tree", "-rz", "--full-tree", revision).split(b"\0"):
        if not item:
            continue
        info, name = item.split(b"\t", 1)
        mode, kind, oid = info.split()
        path = Path(name.decode("utf-8"))
        src = ROOT / path
        require(mode in (b"100644", b"100755") and kind == b"blob" and not path.anchor
                and ".." not in path.parts and src.is_file() and src.resolve() == src,
                "non-regular source entry")
        data = src.read_bytes()
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest().encode()
        require(blob == oid, "working bytes differ from Git at " + str(path))
        dest = tree / path
        dest.parent.mkdir(exist_ok=True, parents=True)
        with dest.open("xb") as f:
            f.write(data)
        if mode == b"100755":
            dest.chmod(0o755)
    module = tree / payments.MODULE
    with module.open("ab") as f:
        f.write((tree / payments.FIXTURES / (which + ".rs")).read_bytes())
    return module


def isolated_env(home):
    home.mkdir(mode=0o700)
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")
           if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), TEMP=str(home), TMP=str(home),
               TMPDIR=str(home), CARGO_NET_OFFLINE="true", RAYON_NUM_THREADS="2",
               RUST_MIN_STACK="33554432", RUST_BACKTRACE="0", RUST_TEST_THREADS="1",
               HEGEMON_MINE="0", HEGEMON_BOOTSTRAP_AUTHORING="0", HEGEMON_SEEDS="")
    return env


def build_env(home):
    env = isolated_env(home)
    for key in ("SDKROOT", "INCLUDE", "LIB", "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER"):
        if key in os.environ:
            env[key] = os.environ[key]
    env.update(CARGO_HOME=os.environ.get("CARGO_HOME", str(Path.home() / ".cargo")),
               RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
               RUSTUP_TOOLCHAIN=RUST, RUSTUP_AUTO_INSTALL="0", CARGO_INCREMENTAL="0",
               CARGO_BUILD_JOBS=os.environ.get("CARGO_BUILD_JOBS", "2"))
    return env


def build(tree, env, binary):
    result = subprocess.run(BUILD, check=True, cwd=tree, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    programs = []
    for line in result.stdout.splitlines():
        row = json.loads(line)
        if (row.get("reason") == "compiler-artifact" and row.get("executable")
                and row["target"]["name"] == "hegemon_node" and row["profile"]["test"]
                and Path(row["manifest_path"]).resolve() == tree / "node/Cargo.toml"):
            programs.append(Path(row["executable"]).resolve(strict=True))
    require(len(programs) == 1 and programs[0].parent == tree / "target/release/deps",
            "expected exactly one native hegemon-node test binary in the private build")
    shutil.copyfile(programs[0], binary)
    binary.chmod(0o700)
    return result.returncode


def public_log(lines, selector, which):
    # The history reader validates every event. Allow only the harness, public
    # fixture output and non-identifying wallet progress alongside those events.
    for raw in lines[2:]:
        line = raw.removeprefix("test " + selector + " ...").strip()
        if line in ("", "ok", "running 1 test"):
            continue
        if line.startswith("PAID_EVENT "):
            require(which == "capture", "unexpected event outside disposable capture")
            continue  # Exact JSON fields and values checked by payments.history.
        require(re.fullmatch(
            r"test result: ok\. 1 passed; 0 failed; 0 ignored; 0 measured; [0-9]+ filtered out; finished in [0-9.]+s"
            r"|wallet-progress stage=(?:checkpoint|unlock) current=\d+ target=\d+ notes=\d+ elapsed_ms=\d+"
            r"|DISPOSABLE_THRESHOLD source_h=1 position=0 miner_atoms=400000000 distinct_approvals=2 "
            r"repeated_rejected=true premature_rejected=true final_h=195 payout_atoms=200000000 all_inputs_consumed=true"
            r"|HTLC (?:claim|refund) canonical payout height=\d+ atoms=\d+ actor=\d+"
            r"|REPLAY detached_height=\d+ canonical_proofs=\d+"
            r"|RECONCILED paid=\d+ fees_atoms=\d+ gross_issued_atoms=\d+ pending_atoms=\d+"
            r"|CAPTURE_REPLAY height=\d+ tip=[0-9a-f]{64} forks=\d+ controls=\d+"
            r"|REPLAY_RECORDS sha256=[0-9a-f]{64}", line),
            "unexpected native test output withheld")


def run_step(which, binary, evidence, source, payments, release, gate):
    selector = payments.PREFIX + payments.TESTS[which]
    args = ["--ignored", "--exact", selector, "--test-threads=1", "--nocapture"]
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="p126-") as scratch:
        base = Path(scratch).resolve()
        tree = base / "src"
        module = test_copy(tree, source["source_head"], which, payments)
        src_hash = release.digest(module)
        print(which, " ".join(BUILD), flush=True)
        code = build(tree, build_env(base / "build-home"), binary)
        require(release.digest(module) == src_hash, "instrumented source changed during build")
        exe_hash = release.digest(binary)
        run = base / "run"
        records = run / "records"
        records.mkdir(parents=True)
        if which == "replay":
            # Only the 267 public files cross into the wallet-free replay.
            for name, data in payments.unpack(payments.packed(evidence / "records")).items():
                (records / name).write_bytes(data)
        print(which, " ".join(args), flush=True)
        child = subprocess.run([str(binary), *args], cwd=run, env=isolated_env(base / "test-home"),
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        (evidence / (which + ".status")).write_bytes(f"{child.returncode}\n".encode())
        require(child.returncode == 0, f"{which} exited {child.returncode}, private output withheld")
        require(release.digest(binary) == exe_hash, "test binary changed during execution")
        log = f"{exe_hash} {binary.name}\n{src_hash} {payments.MODULE}\n".encode() + child.stdout
        lines = payments.process(gate, which, log, exe_hash)
        public_log(lines, selector, which)
        (evidence / (which + ".log")).write_bytes(log)
        frames = payments.unpack(payments.packed(records))
        if which == "capture":
            (evidence / "records").mkdir()
            for name, data in frames.items():
                (evidence / "records" / name).write_bytes(data)
        else:
            require(frames == payments.unpack(payments.packed(evidence / "records")),
                    "replay mutated public history")
    return lines, dict(build=BUILD, build_exit=code, executable=binary.name, args=args,
                       module_sha256=src_hash, binary_sha256=exe_hash, log_sha256=gate.sha(log),
                       exit=child.returncode, elapsed_seconds=round(time.monotonic() - started, 3))


def main():
    require(sys.version_info >= (3, 10) and sys.flags.isolated and sys.dont_write_bytecode,
            "use python3 -I -B on Python 3.10 or newer")
    require(os.environ["CARGO_NET_OFFLINE"] == "true", "offline Cargo required")
    source = check_source()
    job = {k: os.environ[k] for k in ("GITHUB_SHA", "GITHUB_JOB", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")
           if k in os.environ}
    require(all(re.fullmatch("[a-zA-Z0-9_.-]+", v) for v in job.values()), "invalid job identity")
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_v012_release as release
    import qualify_v012_isolated as intake
    import record_v012_isolated as recorder
    import v012_authorization as gate
    import v012_blake3
    import v012_isolated as payments
    import v012_reward as reward

    triple, label = os.environ["NATIVE_TRIPLE"], os.environ["PLATFORM"]
    require(intake.LABELS.get(triple) == label, "wrong platform label")
    machine = platform.machine().lower()
    require(machine in (("arm64", "aarch64") if label == "macos-arm64" else ("amd64", "x86_64")),
            "wrong native host architecture")
    head, tree = payments.build_origin(gate, payments.source_commit("HEAD").hex(), decision=False)
    require((head, tree) == (source["source_head"], source["source_index_tree"]), "wrong origin")
    pins = gate.parse((ROOT / release.PINS).read_bytes())
    manifest = (ROOT / release.MANIFEST).read_bytes()
    require(gate.sha(manifest) == pins["manifest_sha256"]
            and gate.sha(gate.parse(manifest)["funding_address"].encode()) == pins["funding_sha256"],
            "published funding identity changed")
    policy = release.load_module("check_private_spend_launch_authorization")
    reward.BLAKE3 = v012_blake3.digest
    require(TARGET.is_dir() and TARGET.resolve() == TARGET, "expected native build target directory")
    binaries, output = TARGET / "paid-binaries", TARGET / "paid"
    require(not output.exists() and not output.is_symlink(), "refusing to overwrite paid evidence")
    binaries.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="paid-", dir=TARGET) as scratch:
        work = Path(scratch).resolve()
        env = build_env(work / "tools")
        rustc = subprocess.check_output(["rustc", "-vV"], text=True, env=env)
        require("host: " + triple in rustc.splitlines() and "release: " + RUST in rustc.splitlines(),
                "expected the pinned native Rust compiler")
        cargo = subprocess.check_output(["cargo", "-V"], text=True, env=env).strip()
        require(cargo.startswith("cargo " + RUST + " "), "expected pinned Cargo")
        evidence = work / "verified"
        evidence.mkdir(mode=0o700)
        programs, lines, steps = {}, {}, {}
        for which in ("capture", "replay"):
            programs[which] = binaries / (which + (".exe" if os.name == "nt" else ""))
            lines[which], steps[which] = run_step(which, programs[which], evidence, source,
                                                 payments, release, gate)
        # Reuse the non-authorizing recorder and history checker directly.
        # Older release.source() and maintenance eligibility bind a different tree.
        host = recorder.record(evidence, triple, source, programs)
        for which, step in steps.items():
            require(host[which + "_sha256"] == step["binary_sha256"]
                    and host[which + "_log_sha256"] == step["log_sha256"]
                    and host[which + "_exit"] == step["exit"], "process evidence changed")
        records = payments.unpack(payments.packed(evidence / "records"))
        # The locked BLAKE3 reader starts a helper. Give it the same offline,
        # deployment-free build environment as the test builds.
        previous = os.environ.copy()
        try:
            os.environ.clear()
            os.environ.update(env)
            result = payments.history(gate, policy, reward, {"registry": {"identity": pins}},
                                      records, lines["capture"], lines["replay"])
        finally:
            os.environ.clear()
            os.environ.update(previous)
        require(result["records_sha256"] == host["records_sha256"] and check_source() == source,
                "verified history or candidate changed")
        summary = dict(schema="hegemon.v0126.disposable-payments.v1", **source,
                       platform=triple, label=label, machine=machine, rustc=rustc, cargo=cargo,
                       job=job, steps=steps, relation_digest=pins["relation_digest"],
                       manifest_sha256=pins["manifest_sha256"], funding_sha256=pins["funding_sha256"],
                       profile=payments.PROFILE, history=result, record_count=len(records),
                       controller_sha256=release.digest(Path(__file__)),
                       cargo_lock_sha256=release.digest(ROOT / "Cargo.lock"),
                       host_sha256=gate.sha(gate.encode(host) + b"\n"), isolated_test_only=True,
                       production_authorized=False, launch_authorized=False, publishable=False)
        (evidence / "isolated.json").write_bytes(gate.encode(host) + b"\n")
        (evidence / "summary.json").write_bytes(gate.encode(summary) + b"\n")
        require({p.name for p in evidence.iterdir()} == {
            "records", "capture.log", "replay.log", "capture.status", "replay.status",
            "isolated.json", "summary.json"}, "unexpected payment evidence")
        evidence.rename(output)
        print("Verified disposable Development payments on", label, gate.encode(result).decode())


if __name__ == "__main__":
    main()
