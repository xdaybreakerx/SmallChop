#!/usr/bin/env bash
# Run on Dione inside the private directory holding repo.bundle and tools/.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd); cd "$root"
mkdir -p tmp k6
docker images -q --no-trunc | sort -u > images.before
docker images --format '{{.Repository}}:{{.Tag}}' | sort > image-tags.before
docker builder du --verbose 2>/dev/null | awk '/^ID:/{print $2}' | sort > cache.before || true
docker system df > df.before
git clone -q repo.bundle src
for v in base cand cand-diag; do
  git clone -q src "$v"
  rev=caa8b997008d528bea1ecfd1359d2e752ea89342
  [ $v = base ] && rev=623ea2296eda741fe391be46d9c396656b65b459
  git -C "$v" checkout -q $rev
done
python3 -I tools/variants.py diag "$root/cand-diag"
git -C cand-diag diff > cand-diag.patch
cd k6
base=https://github.com/grafana/k6/releases/download/v2.3.0
curl -fsSLO $base/k6-v2.3.0-linux-amd64.tar.gz
curl -fsSLO $base/k6-v2.3.0-checksums.txt
grep ' k6-v2.3.0-linux-amd64.tar.gz$' k6-v2.3.0-checksums.txt | sha256sum -c -
tar xzf k6-v2.3.0-linux-amd64.tar.gz --strip-components=1
./k6 version
