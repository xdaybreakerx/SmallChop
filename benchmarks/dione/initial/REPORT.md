# SmallChop #38: controlled Dione comparison

Baseline `623ea2296eda741fe391be46d9c396656b65b459`; candidate `54fe7d317b214a8d85ff87adc5f7a159aef3bfd2`.
Measured 2026-12-28 14:06–14:38 UTC. Criteria: [protocol](tools/PROTOCOL.md), declared before measuring.

## Verdict
The candidate **fails the declared regression criteria**. All 24 points qualified (3 per revision per rate): no drops, no HTTP errors,
exact 308/Location and native path counters. No failed points occurred and no extra pairs were needed.

Medians of per-run values (not pooled percentiles), baseline → candidate:

| Offered RPS | p50 ms | p95 ms | p99 ms | app CPU µs/request | Flags |
|---|---|---|---|---|---|
| 1,000 | 0.208 → 0.233 | 0.284 → 0.311 | 0.346 → 0.371 | 122.3 → 149.7 (+22 %) | CPU |
| 5,000 | 0.176 → 0.216 | 0.323 → 0.307 | 0.963 → 1.366 (+42 %) | 91.5 → 120.7 (+32 %) | p99, CPU |
| 8,000 | 0.181 → 0.233 | 0.310 → 0.510 (+65 %) | 3.039 → 4.298 (+41 %) | 85.7 → 108.3 (+26 %) | p95, p99, CPU |
| 11,000 | 0.196 → 0.272 | 0.844 → 9.142 (10.8×) | 6.187 → 18.401 (3.0×) | 80.2 → 89.6 (+12 %) | p95, p99 |

Achieved RPS matched offered RPS for both (no rate or reliability regression). The candidate's p95 increase at 1,000 (+0.027 ms, +9.5 %) is below threshold.

At 11,000 the candidate app averaged 0.99 of its 1-CPU quota and was throttled 3.8–4.0 s per 30 s window (baseline 0.88 cores, 0.04–0.08 s).
Host idle stayed >= 42 %, steal 0, k6 about 2.4 cores, so the app quota, not the host or generator, is the evident constraint.
The smaller CPU-per-request difference there does not mean less overhead: the candidate is at its quota.

## Where the extra work shows (medians, baseline → candidate)
| RPS | dockerd CPU µs/req | containerd CPU µs/req | GC cycles | GC CPU ms | approx. allocated bytes/req | app write bytes/req | write syscalls/req |
|---|---|---|---|---|---|---|---|
| 1,000 | 71 → 117 | 18 → 41 | 11 → 12 | 7 → 10 | 4893 → 5033 | 317 → 579 | 2.2 → 3.2 |
| 5,000 | 49 → 88 | 4 → 22 | 50 → 57 | 69 → 92 | 4558 → 5327 | 317 → 578 | 2.2 → 3.1 |
| 8,000 | 43 → 78 | 3 → 19 | 80 → 90 | 137 → 167 | 4574 → 5413 | 316 → 578 | 2.1 → 3.1 |
| 11,000 | 42 → 68 | 2 → 15 | 108 → 121 | 221 → 397 | 4693 → 5227 | 315 → 578 | 2.1 → 3.0 |

Candidate emits one JSON completion log per request (about 215 bytes, about 71 MB per 11,000-RPS point); baseline emits none per request.
Native counts: candidate metric delta and completion-log line count each equal k6 requests at all 12 points; no WARN/ERROR lines.
Baseline has no request metrics or logs, so its native evidence is Redis hits and Mongo reads only.

The cost is consistent with per-request logging plus metrics/request-ID work, but **this run does not separate those causes**
(no experimental builds). #38 lists isolation as optional; #39 covers logging backpressure.

## Conditions
- Dione: KVM guest, 8 vCPU (i5-12500T), 15.5 GiB, Linux 7.0.0-56; Docker 29.1.3, Compose 2.40.3, json-file logging, cgroup v2.
- Builds: golang:1.27.1-alpine → alpine:3.24.2; k6 2.3.0 (checksum verified). Both checkouts clean.
- Direct Go, warm Redis, 1,000 VUs, 30 s + 5 s warm-up, 1,000 fixtures, 1 CPU per service (app 512 MiB, Mongo 1 GiB, Redis 256 MiB).
- Each point: fresh disposable Compose project, serial, order alternated.

## Departures and limits
- `tools/point.py` wraps the unchanged `suite.py` in memory to add `GODEBUG=gctrace=1` (both revisions) and host/cgroup snapshots.
  Candidate `/metrics` was read before and after the window; nothing scraped it during load.
- Image IDs differ between invocations although every `go build` step was cached (12/12 per revision). Binary SHA-256 of the final images:
  base `44eeb3891a928335e3629f4e321b4aa88d9364a30dbfbc9b5561b376ac7068f7`, candidate `bf7bb9d5fabef2a86febb7d271b922bbe0df28a2454df16abe432b6e69512379`.
- Allocation volume is estimated from integer-MB gctrace heap values. Allocation counts and CPU profiles were not obtainable without changing builds.
  Log I/O is measured as log bytes, app writes and daemon CPU, not physical disk latency. Daemon CPU also includes `docker stats` sampling.
- App CPU covers the k6 window including startup and drain.
- The guest also ran unrelated background services. Hypervisor neighbours could not be checked.
- Three 30 s runs per cell on a shared generator/service host. No production capacity or SLO claim. Historical Dione figures are not mixed in.

## All points
| Run | Q | RPS | p50 | p95 | p99 | drops warm/meas | errors | idle % | k6 cores | app µs/req | GC | reasons |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 01-base-r1000-rep1 | yes | 1000 | 0.210 | 0.289 | 0.353 | 0/0 | 0 | 88 | 0.51 | 123.3 | 11 |  |
| 02-cand-r1000-rep1 | yes | 1000 | 0.235 | 0.312 | 0.371 | 0/0 | 0 | 87 | 0.52 | 150.3 | 12 |  |
| 03-cand-r5000-rep1 | yes | 5000 | 0.216 | 0.312 | 1.366 | 0/0 | 0 | 66 | 1.38 | 120.7 | 57 |  |
| 04-base-r5000-rep1 | yes | 5000 | 0.175 | 0.323 | 0.827 | 0/0 | 0 | 72 | 1.27 | 91.5 | 50 |  |
| 05-base-r8000-rep1 | yes | 8000 | 0.183 | 0.310 | 3.029 | 0/0 | 0 | 62 | 1.81 | 85.7 | 80 |  |
| 06-cand-r8000-rep1 | yes | 8000 | 0.231 | 0.510 | 4.517 | 0/0 | 0 | 53 | 1.93 | 107.6 | 90 |  |
| 07-cand-r11000-rep1 | yes | 11000 | 0.272 | 9.161 | 18.559 | 0/0 | 0 | 43 | 2.41 | 89.7 | 121 |  |
| 08-base-r11000-rep1 | yes | 11000 | 0.196 | 0.844 | 6.187 | 0/0 | 0 | 50 | 2.37 | 80.5 | 109 |  |
| 09-cand-r1000-rep2 | yes | 1000 | 0.233 | 0.311 | 0.380 | 0/0 | 0 | 88 | 0.52 | 149.7 | 11 |  |
| 10-base-r1000-rep2 | yes | 1000 | 0.208 | 0.283 | 0.346 | 0/0 | 0 | 90 | 0.50 | 122.3 | 11 |  |
| 11-base-r5000-rep2 | yes | 5000 | 0.178 | 0.324 | 0.963 | 0/0 | 0 | 70 | 1.33 | 93.1 | 50 |  |
| 12-cand-r5000-rep2 | yes | 5000 | 0.216 | 0.307 | 1.434 | 0/0 | 0 | 66 | 1.38 | 120.7 | 57 |  |
| 13-cand-r8000-rep2 | yes | 8000 | 0.233 | 0.519 | 4.298 | 0/0 | 0 | 53 | 1.92 | 108.3 | 90 |  |
| 14-base-r8000-rep2 | yes | 8000 | 0.181 | 0.305 | 3.039 | 0/0 | 0 | 63 | 1.78 | 86.0 | 80 |  |
| 15-base-r11000-rep2 | yes | 11000 | 0.196 | 0.827 | 5.561 | 0/0 | 0 | 50 | 2.34 | 80.0 | 108 |  |
| 16-cand-r11000-rep2 | yes | 11000 | 0.270 | 8.730 | 17.680 | 0/0 | 0 | 43 | 2.40 | 89.6 | 121 |  |
| 17-base-r1000-rep3 | yes | 1000 | 0.204 | 0.284 | 0.346 | 0/0 | 0 | 90 | 0.50 | 119.8 | 11 |  |
| 18-cand-r1000-rep3 | yes | 1000 | 0.232 | 0.303 | 0.369 | 0/0 | 0 | 87 | 0.51 | 149.7 | 12 |  |
| 19-cand-r5000-rep3 | yes | 5000 | 0.217 | 0.305 | 1.162 | 0/0 | 0 | 66 | 1.39 | 121.4 | 57 |  |
| 20-base-r5000-rep3 | yes | 5000 | 0.176 | 0.317 | 0.968 | 0/0 | 0 | 73 | 1.28 | 90.9 | 50 |  |
| 21-base-r8000-rep3 | yes | 8000 | 0.181 | 0.327 | 3.585 | 0/0 | 0 | 61 | 1.79 | 85.5 | 80 |  |
| 22-cand-r8000-rep3 | yes | 8000 | 0.234 | 0.481 | 3.611 | 0/0 | 0 | 53 | 1.93 | 108.6 | 88 |  |
| 23-cand-r11000-rep3 | yes | 11000 | 0.272 | 9.142 | 18.401 | 0/0 | 0 | 43 | 2.40 | 89.6 | 119 |  |
| 24-base-r11000-rep3 | yes | 11000 | 0.196 | 1.097 | 7.803 | 0/0 | 0 | 51 | 2.35 | 80.2 | 108 |  |

[Per-run CSV](points.csv) · [Study overview and reproduction](../README.md)
