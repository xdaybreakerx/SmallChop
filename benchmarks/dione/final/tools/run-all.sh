#!/usr/bin/env bash
# Run on Dione after setup.sh: Part A, Part B, Part C.
set -uo pipefail
root=$(cd "$(dirname "$0")/.." && pwd); cd "$root"
export PYTHONDONTWRITEBYTECODE=1 TMPDIR="$root/tmp"
python3 -B tools/campaign.py "$root" > campaign.stdout 2>&1
python3 -B tools/diag_campaign.py "$root" > diag.stdout 2>&1
mkdir recovery
(cd cand && timeout -s INT -k 60 900 python3 -B scripts/check-dependencies.py > "$root/recovery/cand.json" 2> "$root/recovery/cand.err"; echo $? > "$root/recovery/cand.exit")
python3 -B tools/analyze.py results . > analysis.stdout 2>&1
touch ALL-DONE
