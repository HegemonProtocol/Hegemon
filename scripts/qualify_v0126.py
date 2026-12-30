#!/usr/bin/env python3
"""Verify one immutable v0.12.6 maintenance build. No signing or release authority."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path.cwd().resolve()
PIN = json.loads(Path(__file__).with_name("v0126.json").read_bytes())


def git(*args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=ROOT,
                                   stdin=subprocess.DEVNULL, timeout=180)


def check_checkout():
    if (git("rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines() != [PIN["commit"], PIN["tree"]]
            or os.environ["SOURCE_SHA"] != PIN["commit"] or os.environ["SOURCE_TREE"] != PIN["tree"]
            or os.environ["SOURCE_DIGEST"] != PIN["sha256"]
            or git("status", "--porcelain", "--untracked-files=all")):
        raise ValueError("pinned, clean native source required")
    base = "bc5864c5c1b286fa613f6aeb7dce6d0e114eca24"
    if git("rev-parse", base + "^{tree}").strip() != b"e8ff413abdb091a19c8ef3ca50d91de6b875e7f3":
        raise ValueError("wrong maintenance parent")
    for ref in [base, *PIN["pulls"].values()]:
        git("merge-base", "--is-ancestor", ref, "HEAD")
    changed = git("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, "HEAD", "--")
    if sorted(changed.decode().split("\0")[:-1]) != sorted(PIN["delta"]):
        raise ValueError("unreviewed maintenance changes")
    for name, expected in PIN["delta"].items():
        path = ROOT / name
        if (path.resolve() != path or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected
                or not git("ls-tree", "HEAD", "--", name).startswith(b"100644 blob ")):
            raise ValueError("unreviewed input " + name)
    git("diff", "--exit-code", "--no-ext-diff", "--name-only", base, "HEAD", "--",
        ".cargo", "Cargo.lock", ":(glob)**/Cargo.toml", "config/mainnet", "consensus",
        "consensus-light-client", "circuits", "protocol", "state", "pq-noise", "zk",
        "release-evidence", "scripts/check_v012_release.py", "scripts/v012_authorization.py",
        "scripts/v012_maintenance.py", "scripts/check_v012_scope.py", "scripts/maintenance",
        ".github/workflows/release.yml")


check_checkout()
sys.path.insert(0, str(ROOT / "scripts"))
from check_v012_release import (CONTRACT, CONTRACT_SHA256, PINS, MANIFEST, FIXTURE, INVENTORY,
                                VERSION, bound_package, evidence, qualification_products,
                                require, digest, sha, load_module, unpack_verified, ordinary,
                                verify_backend_fixture)


def candidate_source():
    check_checkout()
    require(digest(ROOT / CONTRACT) == CONTRACT_SHA256 ==
            "5266a3cd0aa406ce8aba8bfaf04aa53ef0299a7e2c7d5a836d11ad70324df692", "contract differs")
    data = json.loads((ROOT / CONTRACT).read_bytes())
    require(data["version"] == VERSION == "0.12.3" and data["production_authorized"] is False
            and data["approval"] is None and data["final_identity"] == data["identity"],
            "historical contract changed")
    inventory = dict(line.split("  ", 1)[::-1] for line in (ROOT / INVENTORY).read_text().splitlines())
    require(len(inventory) == 587 and len(data["controls"]) == 67, "wrong control count")
    # Only changed rows receive new hashes. Include changes in the preceding
    # wallet-only releases. The complete checkout and delta have separate pins.
    measured = {}
    for group, rows in (("controls", data["controls"]), ("build", inventory)):
        changed = {path: digest(ROOT / path) for path, old in rows.items() if digest(ROOT / path) != old}
        require(changed == PIN["changed_" + group], "unexpected frozen inventory difference")
        measured[group] = changed
    package = load_module("package_v012_candidate")
    require(package.VERSION == package.build.VERSION == "0.12.6"
            and package.build.NETWORK_VERSION == VERSION, "wrong product or network version")
    for path, constant in (("node/src/lib.rs", "NODE_VERSION"), ("wallet/src/lib.rs", "RELEASE_VERSION")):
        require(re.findall(r'^pub const ' + constant + r': &str = "([^"]+)";$', (ROOT / path).read_text(), re.M)
                == ["0.12.6"], "wrong product constant")
    env = package.build.build_env()
    head, tree = package.build.clean(ROOT, env)
    package.stock.verify_launcher_policy(ROOT)
    source_digest = package.stock.source_tree_sha256(ROOT)
    require(source_digest == PIN["sha256"] == package.previous.committed_tree_sha256(ROOT, head),
            "worktree, controller and immutable source differ")
    pins = package.build.parse(package.build.read(ROOT / PINS))
    require(pins == data["identity"] and pins["manifest_sha256"] == digest(ROOT / MANIFEST)
            and pins["version"] == VERSION and pins["mode"] == "release"
            and pins["network"] == "mainnet" and pins["proof"] == "SMZL", "source pins differ")
    network = package.build.parse(package.build.read(ROOT / MANIFEST))
    canonical = json.dumps(network, separators=(",", ":")).encode()
    require(hashlib.sha512(b"hegemon.native.network-manifest.sha512.v1\0" + canonical).hexdigest()
            == pins["manifest_digest"], "canonical network digest differs")
    require(sha(network["funding_address"].encode()) == pins["funding_sha256"]
            and network["genesis_message_sha256"] == pins["genesis_message_sha256"]
            == sha("Au nom de la liberté".encode())
            and network["genesis_timestamp_ms"] == 1797606000000
            and network["pow_bits"] == 0x1903130f, "release genesis or treasury differs")
    load_module("v012_authorization").proposal(ROOT, pins)
    proof = verify_backend_fixture(data, pins)
    return dict(schema="hegemon.v0126.measured-source.v1", source_head=head, source_index_tree=tree,
                relation_inputs=proof["source_inputs"], cargo_lock_sha256=proof["cargo_lock_sha256"],
                source_tree_sha256=source_digest, contract_sha256=CONTRACT_SHA256,
                pins=pins, historical_inventory_sha256=digest(ROOT / INVENTORY),
                controller_sha256=digest(Path(__file__)), product_version="0.12.6",
                measurement_sha256=digest(Path(__file__).with_name("v0126.json")),
                measured_changes=measured, fixture_sha256=data["controls"][FIXTURE],
                production_authorized=False, publishable=False)


# Preserve the release runner's package, shutdown, loopback, proof and
# evidence checks. This receipt is limited to this measured build.

def qualify(directory, destination):
    out = destination.absolute()
    require(not os.path.lexists(out), "new qualification directory required")
    require(ROOT not in out.resolve().parents or ROOT / "target" in out.resolve().parents,
            "use ignored target/ or a separate output directory")
    before = candidate_source()
    record = bound_package(directory, before)
    out.mkdir(mode=0o700, parents=True)
    evidence(out, "source.json", before)
    evidence(out, "package.json", record)
    package = load_module("package_v012_candidate")
    host = record["target_triple"]
    built_node, artifact_manifest, node_sha = qualification_products(package, record)
    suite = load_module("test_smzl_launcher")
    with tempfile.TemporaryDirectory(dir=out, prefix="checked-") as tmp:
        root = Path(tmp)
        unpack_verified(record, root)
        node = root / "bin" / built_node.name
        require(digest(node) == node_sha, "packaged executable mismatch")
        suite.PINS, suite.MANIFEST = root / PINS, root / MANIFEST
        report = dict(checks=[], smoke=None, production_authorized=False)
        home = root / "test"
        home.mkdir()
        suite.exercise(node, home, report, True)
        require(report["node_sha256"] == node_sha and report["selection"]["pins"] == before["pins"]
                and report["smoke"]["stopped"] and len(report["checks"]) == 56,
                "packaged launcher evidence incomplete")
        report.pop("current", None)
        evidence(out, "launcher.json", report)
        native_log = (home / "node.log").read_text(errors="replace")
        require(f'p2p service listening on 127.0.0.1:{report["smoke"]["peer_port"]}' in native_log
                and "native PQ service stopped" not in native_log, "launcher P2P bind missing")
        (out / "launcher.log").write_text(native_log)
        direct = ordinary(node, root, home, suite, before["pins"],
                          package.build.parse(package.build.read(root / MANIFEST)), out)
        require(digest(node) == node_sha, "packaged node changed")
        evidence(out, "ordinary.json", direct)
    # Exact retained public proof cases. Ownership checks and negative controls stay intact.
    command = [sys.executable, "-I", "-B", "scripts/check_v0115_current_binary_proofs.py",
               "--node-bin", str(built_node), "--artifact-manifest", str(artifact_manifest),
               "--fixture-manifest", str(ROOT / FIXTURE),
               "--output", str(out / "backend")]
    with (out / "backend.log").open("xb") as log:
        subprocess.run(command, cwd=ROOT, env=package.build.build_env(), stdout=log,
                       stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, check=True, timeout=300)
    proof = json.loads((out / "backend/receipt.json").read_bytes())
    require(proof["node_sha256"] == node_sha and proof["target_triple"] == host
            and proof["artifact_manifest_sha256"] == record["artifact_manifest_sha256"]
            and proof["fixture_manifest_sha256"] == before["fixture_sha256"]
            and proof["cargo_lock_sha256"] == before["cargo_lock_sha256"]
            and proof["relation_digest"] == before["pins"]["relation_digest"]
            and proof["cases_verified"] == 5 and proof["production_authorized"] is False
            and proof["execution_harness"]["actual_owned_runs"] == 35
            and proof["processes_reaped"] is True, "unbound backend result")
    require(candidate_source() == before and bound_package(directory, before) == record,
            "inputs changed during qualification")
    hashes = {p.relative_to(out).as_posix(): digest(p) for p in sorted(out.rglob("*")) if p.is_file()}
    result = dict(schema="hegemon.v0126.measured-native.v1", status="PASS_PACKAGED_GENESIS_AND_PROOFS",
                  package=record, identity=before["pins"], node_sha256=node_sha, evidence=hashes,
                  backend_positive=5, backend_negative=30, fresh_chain_lifecycle_verified=False,
                  production_authorized=False, publishable=False)
    evidence(out, "qualification.json", result)
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["source"]:
        result = candidate_source()
        print("Verified source", result["source_head"], result["source_tree_sha256"])
    elif sys.argv[1:] == ["native"]:
        result = qualify(Path("target/v012-package"), Path("target/v012-qualification"))
        print(result["status"], result["node_sha256"], result["package"]["target_triple"])
    else:
        raise SystemExit("choose source or native")
