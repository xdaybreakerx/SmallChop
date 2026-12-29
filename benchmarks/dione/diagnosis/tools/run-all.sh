#!/usr/bin/env bash
# Run on Dione after setup.sh: Part A, Part B, Part C, then allocation microbenchmarks.
set -uo pipefail
root=$(cd "$(dirname "$0")/.." && pwd); cd "$root"
export PYTHONDONTWRITEBYTECODE=1 TMPDIR="$root/tmp"
python3 -B tools/campaign.py "$root" > campaign.stdout 2>&1
python3 -B tools/slow_campaign.py "$root" > slow.stdout 2>&1

mkdir recovery
git clone -q src cand-mitigation && git -C cand-mitigation checkout -q 54fe7d317b214a8d85ff87adc5f7a159aef3bfd2
python3 - <<'PY'
from pathlib import Path
p = Path("cand-mitigation/deploy/compose.local.yml")
t = p.read_text()
assert t.count("\n  app:\n") == 1
p.write_text(t.replace("\n  app:\n", '\n  app:\n    logging: {driver: json-file, options: {max-size: "10m", max-file: "3", mode: non-blocking, max-buffer-size: 4m}}\n'))
PY
git -C cand-mitigation diff > recovery/mitigation-compose.patch
for v in cand cand-mitigation sample; do
  (cd $v && timeout -s INT -k 60 900 python3 -B scripts/check-dependencies.py > "$root/recovery/$v.json" 2> "$root/recovery/$v.err"; echo $? > "$root/recovery/$v.exit")
done

mkdir micro
for v in cand noid idonly nolog discard sample; do
  timeout 600 docker run --rm --name dione39-bench --cpus 1 --memory 2g -v "$root/$v:/src:ro" -v "$root/tools/bench39_test.go.txt:/bench39_test.go:ro" \
    golang:1.27.1-alpine sh -c 'cp -r /src /w && cp /bench39_test.go /w/internal/observability/ && cd /w && go test -run x -bench 39 -benchtime 200000x -count 5 ./internal/observability' > micro/$v.txt 2>&1
done
touch ALL-DONE
