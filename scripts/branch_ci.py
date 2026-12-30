#!/usr/bin/env python3
"""Validate the wallet-integrated main branch. No node release receipts or approvals."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PYTHON = (sys.executable, "-I", "-B")
NODE = "da3923ead3a1496654495909ddb0b590c12aa4e3"
NODE_TREE = "8de6cd992e14538beb0e7c3011369c8d2119e8d5"
WALLET = "bc270d4c3debee26e84856360c83d72320b43252"
WALLET_TREE = "0af9261d1032ddcc94d9a5616796094469b2703e"
# This is the exact wallet-integrated main before the node maintenance changes.
# Compare trees, so a PR merge commit and the resulting main use the same check.
MAIN_BASE = "bc5864c5c1b286fa613f6aeb7dce6d0e114eca24"
MAIN_TREE = "e8ff413abdb091a19c8ef3ca50d91de6b875e7f3"

# Branch tests only. Every entry is a regular non-executable file (100644).
# New product paths require individual review just like replacements.
MAINTENANCE = {
    ".github/workflows/ntime-rolling.yml": "79f3477f536167aab2b350f6e12328693ffe447507f997fd1afe0a263ec74512",
    "crypto/src/hashes.rs": "95ac809105cea6ad2084a1e03e7ac7a25c40b4428a4d350fbbffe3abdb749874",
    "docs/releases/V0.12.md": "e1c66eba727f4f6785457410c6077b37081bff488a875730e327ed49d2923429",
    "network/src/peer_store.rs": "c72feb20fa6ca6ada74520cd5b9978630a88e0e119804d9d9071d9d2a47d527f",
    "network/src/service.rs": "69db7787885bcd1852b270f4785a5e9b0280ccc0d6fe44641dee98341969bbdc",
    "network/src/service/bootstrap.rs": "a50aff0adca2d77a7b8e73e8941d2900589d0ed8991ebaa9f850187f23b5104e",
    "network/src/service/referrals.rs": "6f79a56bef2b90bb7f50b81402473d4ec1e3312aad1272b5409eb85bc305a9f8",
    "network/tests/p2p_integration.rs": "70d9e339ea6886130a6501786722c63ad7b3b78adeefef99b989ef03ccc65040",
    "node/src/bin/native_node.rs": "92b89f5743ffcd2b65421e34c3ad3d882a8ad776c219c8639e513f8b78c21886",
    "node/src/lib.rs": "c16895c58fe53b8401d712f9caee7ffc92d7336a418e1606dfd24daf2f597bd9",
    "node/src/native/block_flow.rs": "50615a37a68b6a5562da471b51708262382c8b6fd6dd6a6caf592147e15a9033",
    "node/src/native/launch_v8_verifier.rs": "3993faf5dad00bd119b8bf01226e920acbc0ba3a6b62dd0ea3f4c140f8823f1b",
    "node/src/native/memory_tests.rs": "e60ceff8e9038add6d7ea57d310033dfa1612b9bd0ddbe84757d5c4ec004e277",
    "node/src/native/mod.rs": "62da256c3e0bf0e91ba7d7456af19f8c3ad7a42653a898cac5f724e74ecee4db",
    "node/src/native/native_proof_binding.rs": "6670342240dcbf1d1c5bd1da9dbe9fbe2ecc742c47d5ccaeec01c6c8cf916a2a",
    "node/src/native/node_impl.rs": "6e83d113f97970065b4c764586334a8f41e1b31809eb8b65b22e8f426953753e",
    "node/src/native/poseidon2_v8_state.rs": "4d3253ea25eda3d246541d1a2b7e4a2d83f2c084f2396e324c72d345fc505076",
    "node/src/native/public_rpc_http_tests.rs": "16a770be2547149edb9e04a93075570a9187180fbb7c94c11a86e026178b9636",
    "node/src/native/restart.rs": "0e39e9fd5190bb066f7c971dbc0a19d119c47d2d6a3abd83db597b6da125ef6a",
    "node/src/native/restart_tests.rs": "6c60c7f4f07d3e0904c86b2f678b1f7253354116bd47ec8e749b33c8121c738d",
    "node/src/native/rpc.rs": "711f2b289e0293666aff606f13cd1f176a50a70a2278341179564ebb0a826ea7",
    "node/src/native/service.rs": "2401dea8d3c1cb5f6f36735260f752e4563135024a41ade69c7d5ac3e8e72c2d",
    "node/src/native/solo_payout_rotation_lifecycle.rs": "49e34c557faf89dcefd4a570a9de624f64b02f9348f5199584df64b023d1e4dc",
    "node/src/native/storage.rs": "afb42460aa3e70e1387f99d7b606c4206d03ec1595202fc66aade22a99c0c9a2",
    "node/src/native/tests.rs": "b8609b9a02228501ae724dca9c492958ad3858131846018886ce17c6ef77172b",
    "node/src/native/transport_tests.rs": "eabe4eec8729ca6e9bfa8d134a4dd61c74a53fa5a12a1f9cb09f688162ba8e24",
    "scripts/audit_branch_binaries.py": "35f908686de205da7981ad06bacc1a3b92ca761fab370b5fe69dd0ab26b5c57b",
    "scripts/build_smzl_candidate.py": "74f6fb1ab8bd0719ecf23ccb90524a436b1623d50aec5c922c5e574f5d81685d",
    "scripts/package_v012_candidate.py": "b6f75d6ad1150c09da9553b9c42e05cf41f34bbddd09ffcf92192dd9c1dd2c5d",
    "scripts/test_audit_branch_binaries.py": "b10b7b5ea3972a5052a8b8737c6f620db867a0fb222f16d5a5aefde29600ab32",
    "scripts/test_build_smzl_candidate.py": "43fc7007bf387f51342e8fc8a3ec3c8bab2eaffee2f621f77a92a51337e3aa99",
    "scripts/test_package_v012_candidate.py": "483c376aff73fbe8467060eea728df21670d27a802415d4ab381149b6f6eb58d",
    "wallet/README.md": "39e282e9a8e93b799fdb242951df93e9092cbfdff5bca814a1aec0c1e5c815df",
    "wallet/src/async_sync.rs": "9a02c9b3a8db632f2f890a8dd469e77e8d9768794fcd849626e0cc97bd31ec99",
    "wallet/src/async_sync/birthday_tests.rs": "d0cd20efff9058cc326b61137d4b0695b96dc12ed0127598192384683b3531b0",
    "wallet/src/bin/private_spend.rs": "abc55437670a08c21de970fc70a8c28115a364f7bcd6ef262d609facc7e12568",
    "wallet/src/bin/private_spend/send.rs": "08707dd9bba4504330170dcd4dad375a96175bfcd8c7293a4f9dbacbdc7940e0",
    "wallet/src/bin/wallet.rs": "ae3e9cac926fdbe8f1a54ba3c94ad39dc997353ec864b2fc826ccc5fcda36a35",
    "wallet/src/error.rs": "546f05b5264d8922afb2e09824aba56e65d66a5cdee5275e4da9a42227c15e10",
    "wallet/src/lib.rs": "a09ea043701a735e3dfc19350f39ed72c4eef8479685ac3f18db1acbe395b4fd",
    "wallet/src/node_rpc/block_sync_tests.rs": "3f8fc9b8e43ba3b2348520840aad83672403878e89b05672ebf6b3d3e0709412",
    "wallet/src/poseidon2_v8_sync.rs": "2782b5506ebac16c36b2232901ee58360e378d8dec6c1149e30076b3daa815ee",
    "wallet/src/private_spend_expiry_tests.rs": "a99a8ce4705a31f5c6cae46f32b1eb4143b443f24c91a7eb73d67f6951f80270",
    "wallet/src/private_spend_tests.rs": "9ed8d103603a8763c6781148cf14dedc2bbe7e6cc6833f911892dc3735549c83",
    "wallet/src/store.rs": "dff37c1e8a3d205a808bc7effc7e8a8b545f1508a22c8c309aa830fa89d7dcda",
    "wallet/src/store/private_spend_page.rs": "3deb47112fedafbce4ae738449c0a8154804c91d820bd8dc44a849c7ccb15182",
    "wallet/src/store/private_spend_replay.rs": "8f630baf984933375c5b1e5afa59df970fe0b2773fa1552c294c5133c06f07fa",
    "wallet/src/store/shared_replay.rs": "018df37501ca115bcefdaa7b99a328b902dc1be9b521201dd2ba878c8a586c37",
    "wallet/src/store/validation_checkpoint.rs": "5dad130d3a2b58f58443f41d82cd97fbf9de021c8bcc88646dd2d42c9cb93cb1",
}

# The governance checker binds its own evidence and both branch CI files.
# Naming only these non-product files avoids a self-referential digest.
SUPPORT = frozenset("""
.agent/DISK_BACKED_STARTUP_REPLAY_EXECPLAN.md
.agent/P2P_CACHE_FAILURE_EXECPLAN.md
.agent/PENDING_PRIVATE_SPEND_PROOF_CACHE_EXECPLAN.md
.agent/V0126_RESTART_EXECPLAN.md
.agent/wallet-recovery-checkpoints/EXECPLAN.md
.agent/wallet-recovery-checkpoints/SHARED.md
DESIGN.md METHODS.md runbooks/p2p_node_vps.md
config/active-goal-progress.json config/formal-security-blueprint.json
config/formal-security-claims.json scripts/branch_ci.py scripts/test_branch_ci.py
""".split())
FORMATTED = "wallet/src/asset_recovery_store.rs"
CONFIG = "config/mainnet/0.12/"
WORKFLOWS = ROOT / ".github/workflows"
CANDIDATE = WORKFLOWS / "ci.yml"
BRANCH = WORKFLOWS / "main-ci.yml"
SHARDS = ("base", "transaction-lib", "transaction-integration", "wallet-base",
          "node-default", "node-minimal")
ORIGINAL = """name: Monorepo CI

on:
  push:
    branches: [ main, 'codex/combined-*', 'codex/v0.11.5-*' ]
  pull_request:
  workflow_dispatch:
"""
STRICT = ORIGINAL.replace(" main,", "").replace("  pull_request:\n",
                                               "  pull_request:\n    branches-ignore: [main]\n")
MAIN = """# Generated by python3 -I -B scripts/branch_ci.py render from ci.yml.
# Branch validation only. Node distribution always requires release.yml.
name: Main CI

on:
  push:
    branches: [main]
  pull_request:
    branches: [main]

permissions:
  contents: read
"""
AUDIT = ("./scripts/security-audit.sh --require-binary "
         "--binary-manifest target/release/hegemon-release-artifacts.json "
         "--node-bin target/release/hegemon-node --binary target/release/wallet "
         "--binary target/release/walletd --binary target/release/private-spend")
DRIVER = "python3 -I -B scripts/branch_ci.py "


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(*args, cwd=ROOT):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=cwd,
                                   stdin=subprocess.DEVNULL, timeout=120)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def render(strict):
    """Bind the candidate body to the original workflow, including every aggregate."""
    require(strict.startswith(STRICT) and sha(strict.replace(STRICT, ORIGINAL, 1).encode()) ==
            "71be498dbbeaa23c8ebe45d84a10eed7ab1a49f1e1c6c6f3c0a22e1a51e81f78",
            "candidate workflow or event routing changed")
    result = strict.replace(STRICT, MAIN, 1)
    matrix = '"test-${{ matrix.shard }}"'
    for before, after in (
        ("Lean lint gate", "Current Rust lint and frozen formatting policy"),
        ("./scripts/check-core.sh lint", DRIVER + "lint"),
        ("./scripts/check-core.sh " + matrix, DRIVER + matrix),
        ("Release PQ binary audit", "Audit current binaries and require distribution refusal"),
        (AUDIT, DRIVER + "audit"),
    ):
        require(result.count(before) == 1, "missing or ambiguous workflow step " + before)
        result = result.replace(before, after)
    return result


def candidate_pr(env):
    event = env.get("GITHUB_EVENT_NAME")
    ref = env.get("GITHUB_REF", "")
    if not event and not ref and not env.get("GITHUB_ACTIONS"):
        return False  # local reproduction
    require(env.get("GITHUB_REF_TYPE") == "branch" and (
        (event == "push" and ref == "refs/heads/main") or
        (event == "pull_request" and re.fullmatch(r"refs/pull/[0-9]+/merge", ref)
         and env.get("GITHUB_BASE_REF") == "main" and env.get("GITHUB_HEAD_REF"))),
        "only main pushes and main pull requests may run this workflow")
    return event == "pull_request" and env["GITHUB_HEAD_REF"].startswith(
        ("codex/combined-", "codex/v0.11.5-"))


def ntime_branch(env):
    # Dispatch, other bases and historical candidates keep the original steps.
    return (env.get("GITHUB_EVENT_NAME") == "pull_request"
            and env.get("GITHUB_BASE_REF") == "main" and not candidate_pr(env))


def verify_delta(changed, entries, read):
    """Check exact membership, mode and bytes. Deleted paths lack a tree entry."""
    unexpected = changed - MAINTENANCE.keys() - SUPPORT
    missing = MAINTENANCE.keys() - changed
    require(not unexpected and not missing,
            f"unexpected paths {sorted(unexpected)}, missing maintenance paths {sorted(missing)}")
    require(set(entries) == changed, "deleted or missing maintenance path")
    for name, mode in entries.items():
        require(mode == b"100644 blob", "unexpected maintenance file mode " + name)
        if name in MAINTENANCE:
            require(sha(read(name)) == MAINTENANCE[name], "changed maintenance input " + name)


def maintenance_delta():
    changed = set(git("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z",
                      MAIN_BASE, "HEAD", "--").decode().split("\0")[:-1])
    # Use Git modes even when the host filesystem ignores executable bits.
    entries = {}
    for record in git("ls-tree", "-z", "HEAD", "--", *sorted(MAINTENANCE.keys() | SUPPORT)).split(b"\0"):
        if not record:
            continue
        header, name = record.split(b"\t", 1)
        path = name.decode()
        if path in changed:
            entries[path] = header.rsplit(b" ", 1)[0]

    def read(name):
        file = ROOT / name
        require(file.is_file() and file.resolve() == file, "non-regular branch input " + name)
        data = file.read_bytes()
        require(data == git("show", "HEAD:" + name), "uncommitted branch input " + name)
        return data

    verify_delta(changed, entries, read)


def verify_inputs():
    require(git("rev-parse", "--is-shallow-repository").strip() == b"false", "full history required")
    require(not git("status", "--porcelain", "--untracked-files=all"), "clean checkout required")
    git("merge-base", "--is-ancestor", NODE, WALLET)
    git("merge-base", "--is-ancestor", WALLET, MAIN_BASE)
    git("merge-base", "--is-ancestor", MAIN_BASE, "HEAD")
    for commit, tree in ((NODE, NODE_TREE), (WALLET, WALLET_TREE), (MAIN_BASE, MAIN_TREE)):
        require(git("rev-parse", commit + "^{tree}").decode().strip() == tree,
                "historical tree differs " + commit)
    maintenance_delta()
    # Reproduce the original node and wallet controls on the immutable parent.
    # Only after the complete delta passed above can a pinned row be superseded.
    # Compare entire source directories, including added files and mode changes.
    git("diff", "--exit-code", "--no-ext-diff", "--name-only", NODE, MAIN_BASE, "--",
        ".cargo", ".github/rulesets", "config/mainnet", "node", "walletd", "circuits",
        "consensus", "consensus-light-client", "crypto", "network", "pq-noise", "protocol",
        "state", "zk", "third_party", "scripts/check-core.sh", "scripts/check_v012_release.py",
        "scripts/check_v012_scope.py", "scripts/check_v012_ntime*.py", "scripts/maintenance")
    git("diff", "--exit-code", "--no-ext-diff", "--name-only", WALLET, MAIN_BASE, "--",
        "wallet", ":(exclude)" + FORMATTED)
    require(git("ls-tree", "HEAD", "--", FORMATTED).startswith(b"100644 blob ")
            and sha((ROOT / FORMATTED).read_bytes()) ==
            "22a9d4ed0a7226759c9f45e96462a8df55247dab6290887f5e9857d0ce21cbb9",
            "expected the rustfmt 1.91.1 output for v0.12.5 asset recovery")
    controls = json.loads(git("show", NODE + ":" + CONFIG + "release-candidate.json"))["controls"]
    inputs = dict(line.split("  ", 1)[::-1] for line in
                  git("show", NODE + ":" + CONFIG + "smzl-build-inputs.sha256").decode().splitlines())
    require(len(controls) == 67 and len(inputs) == 587, "frozen inventory differs")
    for table, docs in ((controls, {"DESIGN.md", "METHODS.md"}), (inputs, set())):
        for path, digest in table.items():
            if path in docs or path.startswith("wallet/"):
                continue  # docs have no release authority, wallet checked against its own commit
            file = ROOT / path
            data = git("show", MAIN_BASE + ":" + path) if path in MAINTENANCE else file.read_bytes()
            require(not file.is_symlink() and sha(data) == digest, "changed node input " + path)
    print("Branch inputs match the v0.12.6 maintenance delta over the v0.12.3 node "
          "and formatted v0.12.5 wallet. No distribution authority.",
          flush=True)


def require_refusal(script, argument):
    result = subprocess.run([*PYTHON, "scripts/" + script, argument], cwd=ROOT,
                            capture_output=True, timeout=120)
    require(result.returncode == 1 and not result.stdout and result.stderr ==
            b"SMZL release check failed. release control mismatch .github/workflows/ntime-rolling.yml\n",
            "expected the specific frozen source refusal from " + script)


def run(*args, cwd=ROOT):
    subprocess.run(args, cwd=cwd, check=True)


def ntime_source(node):
    # The release receipt, candidate inventory and maintenance review describe
    # only the historical checkout. Recheck inherited evidence and the live
    # nTime selectors, including all 41 proof inputs, in the actual PR tree.
    run(*PYTHON, "scripts/check_v012_release.py", "source", cwd=node)
    run(*PYTHON, "scripts/check_v012_inherited.py")
    run(*PYTHON, "scripts/check_v012_ntime_source.py")
    run(*PYTHON, "scripts/test_check_v012_ntime_source.py")
    run(*PYTHON, "scripts/test_check_v012_ntime_candidate.py", cwd=node)
    run(*PYTHON, "scripts/check_v012_ntime_inventory.py", cwd=node)
    run(*PYTHON, "scripts/test_check_v012_ntime_inventory.py", cwd=node)
    run(*PYTHON, "scripts/check_v012_release.py", "maintenance-review-inputs", cwd=node)


def ntime_format(node):
    run(*PYTHON, "scripts/test_check_qualified_formatting.py", cwd=node)
    # formatting(node) reads the pinned policy and runs all three manifests
    # against the current checkout. No postimage exemptions are enabled.
    runpy.run_path(str(ROOT / "scripts/lint_branch.py"))["formatting"](node)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["render", "check", "lint", "audit",
                                            "ntime-route", "ntime-source", "ntime-format",
                                            *("test-" + shard for shard in SHARDS)])
    command = parser.parse_args().command
    if command == "ntime-route":
        print("branch" if ntime_branch(os.environ) else "strict")
        return
    if command in ("ntime-source", "ntime-format"):
        require(ntime_branch(os.environ), "nTime split requires an ordinary main pull request")
    rendered = render(CANDIDATE.read_bytes().decode()).encode()
    if command == "render":
        BRANCH.write_bytes(rendered)
        return
    require(BRANCH.read_bytes() == rendered, "main CI differs from the reviewed candidate job map")
    if candidate_pr(os.environ):
        # The PR merge tree must pass the same qualification as a candidate push.
        require(command != "check", "candidate PRs require the strict workflow commands")
        if command == "audit":
            run(*AUDIT.split())
        else:
            run("./scripts/check-core.sh", command)
        return
    if command.startswith("test-") and command != "test-base":
        run("./scripts/check-core.sh", command)
        return
    verify_inputs()
    require_refusal("check_v012_release.py", "source")
    require_refusal("check_private_spend_launch_authorization.py", "--require-authorized")
    if command in ("check", "test-base"):
        for test in ("test_branch_ci", "test_audit_branch_binaries", "test_check_ci_release_gate_policy"):
            run(*PYTHON, "scripts/" + test + ".py")
    if command == "audit":
        run(*PYTHON, "scripts/audit_branch_binaries.py")
        return
    with tempfile.TemporaryDirectory(prefix="hegemon-node-control-") as temp:
        node = Path(temp) / "node"
        git("clone", "--quiet", "--local", "--shared", "--no-checkout", str(ROOT), str(node))
        git("checkout", "--quiet", "--detach", NODE, cwd=node)
        require(git("rev-parse", "HEAD^{tree}", cwd=node).strip() == NODE_TREE.encode()
                and not git("status", "--porcelain", cwd=node), "dirty historical checkout")
        if command == "ntime-source":
            ntime_source(node)
        elif command == "ntime-format":
            ntime_format(node)
        elif command == "lint":
            run(*PYTHON, "scripts/lint_branch.py", node)
        elif command == "test-base":
            run("bash", "scripts/test-branch-base.sh", node)
        else:
            for script in (["check_v012_release.py", "source"], ["check_v012_ntime_inventory.py"]):
                subprocess.run([*PYTHON, "scripts/" + script[0], *script[1:]], cwd=node, check=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"Branch CI rejected. {exc}")
