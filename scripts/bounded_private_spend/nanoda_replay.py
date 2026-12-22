#!/usr/bin/env python3
"""Replay the reviewed 17 theorem roots with independent Nanoda type checking.

Supply prebuilt leanprover/lean4export 86e4a339507466921dc8c5417c8cb1de1ce7df60
and ammkrn/nanoda_lib 7aa17cf6d5aca6a298db935f5a317076db2d1e25. The caller
is responsible for the origin of the executables. No network or setup here.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

MODULE = "Hegemon.Policy.BoundedPrivateSpend"
EXPORT_SHA256 = "4fbb81217d210fef54053c7f79f5adcce6ed3322a4fa0a2973308b942878c325"


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "lean", "exporter", "nanoda", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    src, lean, exporter, nanoda, out = (
        path.resolve() for path in (args.source, args.lean, args.exporter, args.nanoda, args.out)
    )
    audit = src / "AuditBoundedPrivateSpend.lean"
    module = Path(*MODULE.split(".")).with_suffix(".lean")
    require(digest(audit) == "5ad55ef0fe80a4154d4ff11c1c3af15d0a77a9a258a6b71d0d237b0a46304cd0",
            "Audit root file differs from the reviewed fixture")
    require(digest(src / module) == "86f17d66097d18de1230d0fac5c2eca6433ac0c35a59916807d42def0f6e154b",
            "Module differs from the reviewed fixture")
    roots = re.findall(r"^#print axioms (\S+)$", audit.read_text(), re.M)
    require(len(set(roots)) == len(roots) == 17, "Expected 17 distinct audit roots")
    out.mkdir(parents=True, exist_ok=False)
    olean = out / module.with_suffix(".olean")
    olean.parent.mkdir(parents=True)
    env = dict(os.environ, LEAN_PATH=str(out), PATH=str(lean.parent) + os.pathsep + os.environ["PATH"],
               LEAN_NUM_THREADS="2")
    env.pop("LEAN_SYSROOT", None)
    subprocess.run([lean, "-j2", "-o", olean, module], cwd=src, env=env, check=True)
    stream = out / "roots.ndjson"
    with stream.open("wb") as handle:
        subprocess.run([exporter, MODULE, "--", *roots], cwd=src, env=env, stdout=handle, check=True)
    require(digest(stream) == EXPORT_SHA256, "Unexpected export. Review before changing the pin.")
    config = dict(export_file_path=stream.name, num_threads=1, nat_extension=True,
                  string_extension=True, permitted_axioms=["propext", "Quot.sound"],
                  unpermitted_axiom_hard_error=True, unsafe_permit_all_axioms=False,
                  pp_to_stdout=True, pp_declars=roots, unknown_pp_declar_hard_error=True,
                  print_axioms=True, print_success_message=True)

    def run(case, **changes):
        cfg = out / (case + ".json")
        cfg.write_text(json.dumps(dict(config, **changes), indent=2) + "\n")
        result = subprocess.run([nanoda, cfg], cwd=out, capture_output=True, text=True)
        (out / (case + ".log")).write_text(f"exit={result.returncode}\n" + result.stdout + result.stderr)
        return result

    good = run("positive")
    require(good.returncode == 0 and not good.stderr and
            good.stdout.splitlines()[-1:] == ["Checked 1645 declarations with no errors"],
            "Nanoda did not report clean success")
    require(re.findall(r"^theorem (\S+)", good.stdout, re.M) == roots, "Theorem list mismatch")
    require(sorted(re.findall(r"^axiom ([\w.]+?)(?:\.\{| )", good.stdout, re.M)) == ["Quot.sound", "propext"],
            "Unexpected admitted axioms")
    forbidden = run("no-quot", permitted_axioms=["propext"])
    require(forbidden.returncode == 1 and 'unpermitted axiom "Quot.sound"' in forbidden.stderr,
            "Expected explicit rejection of Quot.sound")
    # The pinned export ends with the conservation theorem. Use its proposition as its proof.
    prefix, last = stream.read_bytes().rstrip(b"\n").rsplit(b"\n", 1)
    record = json.loads(last)
    record["thm"]["value"] = record["thm"]["type"]
    (out / "bad-term.ndjson").write_bytes(prefix + b"\n" + json.dumps(record, separators=(",", ":")).encode() + b"\n")
    bad = run("bad-term", export_file_path="bad-term.ndjson")
    require(bad.returncode == 101 and "assertion failed: self.def_eq(u, v)" in bad.stderr,
            "Expected a definitional equality failure on the malformed proof")
    print(json.dumps(dict(roots=len(roots), declarations=1645, axioms=config["permitted_axioms"],
                          export_sha256=digest(stream), lean_sha256=digest(lean),
                          exporter_sha256=digest(exporter), nanoda_sha256=digest(nanoda),
                          forbidden_axiom_exit=forbidden.returncode, bad_term_exit=bad.returncode)))


if __name__ == "__main__":
    main()
