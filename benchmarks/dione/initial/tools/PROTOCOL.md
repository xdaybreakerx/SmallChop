# SmallChop #38 protocol (declared before any measurement)
Declared UTC: 2026-12-28T14:04:13Z

Revisions: baseline 623ea2296eda741fe391be46d9c396656b65b459; candidate 54fe7d317b214a8d85ff87adc5f7a159aef3bfd2. Clean, unmodified builds.
Host: Dione (8 vCPU KVM guest). Direct Go ingress, warm Redis (mongo-redis mode), 1,000 k6 VUs, 30 s measurement, 5 s offered-rate warm-up,
1,000 fixtures, 3 s timeout, suite CPU/memory limits (1 CPU per service). k6 2.3.0 on the same host.
Each point is its own suite invocation with a fresh disposable Compose project, run serially.
Rates (offered RPS): 1000, 5000, 8000, 11000. Three pairs per rate, order alternating (base/candidate, candidate/base), rates interleaved within a repetition.
Both revisions get identical GODEBUG=gctrace=1 in the disposable env file (runtime setting, build unchanged). Logging: Docker default driver.

## Point qualification (every failed point is preserved and reported)
1. suite.py rules: every response 308 with exact Location; zero drops in warm-up and measurement; zero HTTP errors;
   native counters exactly confirm the path (one Redis hit per request, no Mongo reads, no fills); no restart/reset; successful latency present.
2. Host headroom over the measurement window: host CPU idle >= 10 % and steal <= 1 %; k6 emits no insufficient-VU warning.
   A point failing only rule 2 is labelled host-limited and excluded from comparisons.
A revision is qualified at a rate with >= 3 qualified points. If either revision has 1 or 2 qualified points at a rate, up to 2 extra
alternating pairs are added at that rate. Zero or persistent shortfall is reported as not qualified.

## Regression criteria (rates where both revisions are qualified)
Compare medians of per-run statistics over qualified runs. Regression if any of:
- p95: candidate higher by > 10 % AND > 0.10 ms
- p99: candidate higher by > 20 % AND > 0.25 ms
- achieved successful RPS lower by > 0.5 %
Material CPU cost: app CPU microseconds per request higher by > 15 %.
Reliability regression: at any rate the candidate has fewer qualified points than baseline (in the first three pairs).
Reported without thresholds: drops, errors, GC cycles/CPU/approximate allocation volume, log bytes, app write bytes, dockerd/containerd CPU, mongo/redis CPU, k6 CPU.
Short shared-host runs; no production capacity claim.
