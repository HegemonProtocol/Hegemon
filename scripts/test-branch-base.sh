#!/usr/bin/env bash
# Branch CI only. Node qualification still uses check-core.sh test-base.
set -euo pipefail

if [ "$#" -ne 1 ]; then
  echo "Usage: bash scripts/test-branch-base.sh PINNED_NODE_CHECKOUT" >&2
  exit 2
fi
if [ -d "${HOME:-}/.elan/bin" ]; then
  export PATH="${HOME}/.elan/bin:$PATH"
fi
export PROPTEST_CASES="${PROPTEST_CASES:-${PROPTEST_MAX_CASES:-64}}"
unset PROPTEST_MAX_CASES

# The release source, full candidate and ancestry lock describe only v0.12.3.
(
  cd -- "$1"
  [ "$(git rev-parse HEAD)" = da3923ead3a1496654495909ddb0b590c12aa4e3 ]
  echo "Replaying frozen v0.12.3 source and inventory checks"
  python3 -I -B scripts/check_v012_release.py source
  python3 -I -B scripts/test_check_v012_ntime_candidate.py
  python3 -I -B scripts/check_v012_ntime_inventory.py
  python3 -I -B scripts/test_check_v012_ntime_inventory.py
)

# Recheck retained controls, evidence and the 41 inputs on the branch itself.
echo "Checking the branch source and running the base suite"
python3 -I -B scripts/check_v012_inherited.py
python3 -I -B scripts/check_v012_ntime_source.py
python3 -I -B scripts/test_check_v012_ntime_source.py
python3 -I -B scripts/check_v012_ntime_history.py \
  scripts/test_check_ntime_rolling_source.py scripts/check_ntime_rolling_source.py \
  scripts/test_check_ntime_rolling_candidate.py
cargo test -p synthetic-crypto
cargo test -p consensus-light-client
cargo test -p consensus
cargo test -p block-circuit
cargo test -p network
cargo test -p protocol-kernel
cargo test -p protocol-shielded-pool
cargo test -p cashvm-bridge
cargo test --test security_pipeline -- --nocapture
python3 -B scripts/check_release_launcher_policy.py >/dev/null
python3 -B scripts/test_check_release_launcher_policy.py
python3 -B scripts/test_release_launcher_boundaries.py
python3 -B scripts/test_release_artifact_manifest.py
python3 -I -B scripts/test_qualify_combined_upgrade.py
python3 -I -B scripts/test_qualify_ntime_rolling.py
python3 -I -B scripts/test_package_v0115_release.py
python3 -I -B scripts/test_prepare_v0115_release.py
python3 -I -B scripts/test_check_v0115_crypto_consumer.py
python3 -B scripts/test_check_release_crypto_profile.py
python3 -B .agent/hardening/smallwood-pqc-zk/test_strict_profile.py
python3 -B scripts/test_check_smallwood_v5_candidate_gate.py
python3 -B scripts/check_smallwood_v5_candidate_gate.py
python3 -B -m unittest discover -s scripts/tests -p test_rp05_crosshost_supervisor.py
python3 -B scripts/test_bitcoin_asic_stratum.py
CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-target}" cargo test --locked \
  --manifest-path experimental/htlc-prototype/Cargo.toml
