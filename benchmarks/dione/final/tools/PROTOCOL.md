# SmallChop PR21 (#39 mitigation) Dione protocol (declared before any measurement)
Declared UTC: 2026-12-28T23:58:50Z

Baseline 623ea2296eda741fe391be46d9c396656b65b459; candidate caa8b997008d528bea1ecfd1359d2e752ea89342 (local, unpushed; git bundle). Clean, unmodified builds.
Host Dione (8 vCPU KVM guest). Temporary private directory, disposable Compose projects, serial, hard 'timeout' on every point and on the whole run.
No product edits, pushes, deployments or daemon setting changes.

## Part A: qualification and regression (identical to #38)
Direct Go, warm Redis (mongo-redis), 1,000 k6 VUs, 30 s + 5 s warm-up, 1,000 fixtures, 3 s timeout, 1 CPU per service (app 512 MiB,
Mongo 1 GiB, Redis 256 MiB), k6 2.3.0 on the same host. Rates 1000, 5000, 8000, 11000. Three pairs per rate, order alternated, rates interleaved.
GODEBUG=gctrace=1 on both. Logging: each revision's own Compose file, confirmed per point by docker inspect:
candidate json-file, max-size 10m, max-file 3, mode non-blocking, max-buffer-size 4m; baseline original (daemon default).

Point qualification (failed points are kept and reported):
1. suite.py rules: every response 308 with exact Location; zero warm-up and measurement drops; zero HTTP errors; one Redis hit per request,
   no Mongo reads, no fills; no restart; latency present.
2. Host CPU idle >= 10 % and steal <= 1 %; no k6 insufficient-VU warning (failing only this = host-limited, excluded).
3. Native logging/metrics: candidate request-counter delta = requests, sampled completion lines within 1 % of requests +/- 5 binomial standard
   deviations, no WARN/ERROR lines; baseline no completion lines.
   (This replaces #38's "one line per request", which the sampled design intentionally no longer provides.)
Qualified revision/rate = >= 3 qualified points. If either has 1 or 2 at a rate, up to 2 extra alternating pairs.

Regression criteria (rates where both are qualified; medians of per-run values over qualified runs). Regression if any of:
p95 higher by > 10 % AND > 0.10 ms; p99 higher by > 20 % AND > 0.25 ms; successful RPS lower by > 0.5 %.
Material CPU cost: app CPU us/request higher by > 15 %. Reliability regression: fewer qualified points than baseline in the first three pairs.
Reported without thresholds: drops, errors, GC, approximate allocation volume, log bytes on disk, app write bytes, dockerd/containerd/redis CPU, k6 CPU.

## Part B: bounded output/outage diagnostics (EXPERIMENTAL; outcomes, not pass/fail)
Build "cand-diag" = candidate plus a loopback-only pprof listener (tools/variants.py diag); request path untouched.
Sink cells replace json-file with a per-container syslog driver to a private unix-socket sink, keeping mode=non-blocking max-buffer-size=4m.
Sink rates: healthy = unlimited; slow = 50 % of the calibrated healthy byte rate for that Redis state; stall = reads nothing during load.
  Redis up (1,000 RPS): up-healthy, up-slow, up-stall; 2 runs each.
  Redis stopped after warm-up: down-healthy, down-slow, down-stall; 2 runs each; down-jsonfile (the candidate's real Compose logging,
  no override) 2 runs; down-stall-blocking (EXPERIMENTAL control: blocking mode, not proposed) 1 run.
Outage load: 1,000 RPS if a 10 s healthy-sink pilot has no errors/drops, else 500 RPS for every outage cell.
Bounds: 30 s load, sink self-releases after 90 s limited, each run under timeout 420 s.
Measured: client latency, exact 308/Location (k6), errors/drops, handler histogram delta, sink bytes and completion/WARN lines versus handled
requests (loss), cache/dependency counters and Mongo read delta, goroutines and those blocked in slog, RSS, app and dockerd cgroup memory, CPU,
/livez probes, restarts.
After load: release sink, restart Redis if stopped, verify 1,000 exact redirects then a pass with 1,000 Redis hits, zero Mongo reads and no new
dependency failures. In rep 1 of each cell, then a Mongo outage with the sink again in the cell's state: cached redirect 308, cold 503 (x50,
timed), /readyz 503, /livez 200; restore, readiness <= 15 s, cold 308 exact.

## Part C
scripts/check-dependencies.py unmodified on the unmodified candidate.
