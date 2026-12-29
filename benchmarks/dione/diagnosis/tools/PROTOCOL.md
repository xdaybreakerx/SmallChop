# SmallChop #39 diagnosis protocol (declared before any #39 measurement)
Declared UTC: 2026-12-28T20:36:22Z

Baseline 623ea2296eda741fe391be46d9c396656b65b459; candidate 54fe7d317b214a8d85ff87adc5f7a159aef3bfd2. Host: Dione, same settings as #38
(direct Go, warm Redis, 1,000 k6 VUs, 30 s + 5 s warm-up, 1,000 fixtures, 3 s timeout, 1 CPU per service, k6 2.3.0, Docker json-file).
Experimental builds are temporary, diagnosis only, never pushed. No async logging is implemented.

## Part A: attribution (8,000 and 11,000 offered RPS; 3 runs per cell; serial; configuration order rotated per rate and repetition)
Ladder (each step adds one component):
  base    stock 623ea22
  noid    candidate; no completion log, no metric updates, no request ID (responseWriter wrapper and all other candidate changes remain)
  idonly  noid + request ID (random, header, context)
  nolog   idonly + metrics  (= candidate with only the completion log removed)
  discard candidate; completion log JSON-encoded to io.Discard
  cand    stock 54fe7d3
Steps: residual=noid-base; ID=idonly-noid; metrics=nolog-idonly; encoding=discard-nolog; log write+Docker ingestion=cand-discard.
Mitigations: sample (log every status>=400, every request that warned, and 1 in 100 of the rest; IDs on every response),
cand-rot (stock, json-file max-size=10m max-file=3), cand-nb (stock, mode=non-blocking max-buffer-size=4m).
Qualification: #38 rules (exact 308/Location, zero warm-up/measurement drops, zero errors, one Redis hit per request, no Mongo reads,
idle>=10%, steal<=1%, no insufficient-VU warning). Additionally metric delta = requests where metrics exist; completion lines = requests for cand,
about 1% for sample, 0 for nolog/idonly/noid/discard; rot/nb lines are reported (retention/drop), not required. Failed points are kept and reported;
no replacement runs unless a cell has 1-2 qualified, then up to 2 extra.
Reported: medians of per-run p50/p95/p99, app CPU us/request, throttled s, GC, dockerd/containerd CPU, app write bytes.
A step difference is called resolved only if the per-run ranges of the two configurations do not overlap. #38 thresholds
(p95 >10% and >0.10 ms; p99 >20% and >0.25 ms; CPU >15%) are applied to each configuration against base.
At 11,000 the candidate is at its CPU quota, so CPU/request there is not additive evidence.

## Part B: local output backpressure (stock candidate request path, plus a loopback-only pprof listener for goroutine dumps; 1,000 RPS)
Sink: private unix-stream syslog receiver used only by this container (per-container syslog driver; no daemon changes).
  normal (unlimited, blocking); slow (50 % of the calibrated normal byte rate, blocking); slow-nb (same sink, non-blocking 4m);
  sample-slow (sample build, same sink, blocking). 3 runs each, order rotated.
  stall (sink reads nothing for the whole 30 s window) blocking and non-blocking: 2 runs each.
Hard bounds: 30 s load, sink self-releases after 90 s, 1 CPU / 512 MiB app, k6 3 s timeout, each point under 'timeout 600'.
Measured: client latency (successful and all), handler histogram delta, errors, drops, sink bytes/lines, goroutines and those blocked in slog,
RSS/cgroup memory, app CPU/throttling, /livez probe during load, native Redis/Mongo counts. Drops/errors under a slow sink are outcomes, not disqualifiers.

## Part C
scripts/check-dependencies.py unmodified on stock candidate (default); on a copy with rotation + non-blocking added to the Compose logging
configuration; and on the sample build (expected to show which documented guarantee sampling breaks).
