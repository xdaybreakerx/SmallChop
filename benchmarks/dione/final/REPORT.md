# SmallChop PR21 (#39 mitigation): Dione qualification

Baseline `623ea2296eda741fe391be46d9c396656b65b459`; candidate `caa8b997008d528bea1ecfd1359d2e752ea89342`. Both clean builds.
Measured 2026-12-29 00:03–01:11 UTC (Dione clock). Criteria: [protocol](tools/PROTOCOL.md), written before measuring; thresholds are the #38 ones.

## Verdict
The candidate **still fails the declared latency criteria**, at 5,000 (p99) and 11,000 RPS (p95 and p99). It passes at 1,000 and 8,000.
CPU is within the 15 % limit at every rate, throughput is unchanged, and no point failed: 24/24 qualified (3 per revision per rate),
no drops or HTTP errors, exact 308/Location, native Redis/Mongo counts, sampled log lines and metric deltas as expected, no WARN/ERROR lines.

Medians of per-run values, baseline → candidate:

| Offered RPS | p50 ms | p95 ms | p99 ms | app CPU µs/request | Flags |
|---|---|---|---|---|---|
| 1,000 | 0.223 → 0.226 | 0.304 → 0.306 | 0.360 → 0.374 | 134.0 → 140.0 (+4 %) | none |
| 5,000 | 0.184 → 0.196 | 0.310 → 0.317 | 0.804 → 1.153 (+43 %) | 101.0 → 108.6 (+7 %) | p99 |
| 8,000 | 0.199 → 0.211 | 0.367 → 0.420 (+14 %, +0.05 ms) | 3.97 → 4.19 | 91.7 → 98.4 (+7 %) | none |
| 11,000 | 0.215 → 0.230 | 1.08 → 3.91 (3.6×) | 5.99 → 11.57 (1.9×) | 85.1 → 88.5 (+4 %) | p95, p99 |

How firm the flags are (n=3):
- 11k p95: clear. Per-run ranges are 0.97–1.39 (base) and 3.89–4.09 (candidate).
- 11k p99: weaker. One baseline run reached 11.86 ms, inside the candidate's 11.38–12.45 range.
- 5k p99: marginal. Ranges are 0.71–0.95 and 0.97–1.50.

At 11k the candidate was throttled 1.56 s per window (median) against 0.22 s. It also did more GC (120 vs 107 cycles, 371 vs 236 ms)
and allocated more (about 5.08 vs 4.48 KB/request). This fits an app near its 1-CPU quota, but **the run does not attribute the cause**:
no experimental builds separate metrics, request IDs, per-request state or sampled logging.

Candidate logging was confirmed by `docker inspect` at every point: json-file, 10m × 3, non-blocking, 4m. Baseline had the default json-file.
Log files at 11k were about 1.3 MB per point (3,307 sampled lines). The unsampled #38 candidate wrote about 121 MB (different day, not a matched comparison).

## Output and Redis-outage diagnostics (EXPERIMENTAL)
Build: candidate plus a loopback pprof listener (`cand-diag.patch`). Sink cells use a per-container syslog driver to a private unix socket,
keeping non-blocking 4m. `down-jsonfile` uses the candidate's real Compose logging. 30 s at 1,000 RPS with 1,000 VUs; 2 runs per cell.

| Cell | ok/requests | client p50/p95/p99 ms | handler p99 ms (histogram) | log lines delivered/handled | goroutines peak | RSS MB |
|---|---|---|---|---|---|---|
| Redis up, healthy sink | all 30,001 | 0.23/0.3/0.4 | 0.2 | ~300 (sampled by design) | ~1,016 | 54 |
| Redis up, slow sink (1.4 KB/s) | all | 0.23/0.3/0.4 | 0.2 | ~280 (sampled) | ~1,016 | 54 |
| Redis up, stalled sink | all | 0.23/0.3/0.4 | 0.2 | ~305 (sampled) | 1,016 | 55 |
| Redis down, healthy sink | all | 0.39/0.5/170–176 | 169–179 | 30,001/30,001 | 1,018–1,056 | 81 |
| Redis down, slow sink (156 KB/s) | all | 0.39/0.5/180–235 | 184–233 | 30,001/30,001 | ~1,020 | 81 |
| Redis down, stalled sink | all | 0.39/0.5/168–186 | 166–188 | **15,685 and 15,678 (48 % lost)** | 1,020–1,028 | 81 |
| Redis down, real json-file | all | 0.39/0.5/176–183 | 175–187 | 30,001/30,001 | ~1,019 | 81–83 |
| Redis down, stalled, **blocking** (control, 1 run, not proposed) | **4,515/13,515**; 9,000 errors, 16,485 drops | all requests time out at 3,000 (p50) | ~59,000 | 13,515/13,515 after release | 10,016 (9,000 blocked in slog) | 402 |

- **Combined outage + stall:** non-blocking kept client latency at the healthy-sink level, with every response an exact 308. The price was silently losing
  about half of the WARN events. The blocking control shows what that setting avoids: RSS near the 512 MiB limit and dockerd cgroup memory 484 → 807 MB.
- **Slow sink lost nothing only because the backlog (about half the output) still fit in the 4 MB buffer over 30 s.** Longer overload would be expected to drop lines.
- **Redis-up cells do not stress the buffer.** With 1 % sampling, 30 s of output is about 85 KB, which socket buffers absorb even when stalled.
- Native counts in every outage cell: redirects 3xx, cache read errors, fill errors, Redis get/set failures and Mongo reads each equal requests.
  In the blocking control they equal handled requests (13,515).
- The histogram now includes log emission: in the blocking control it shows tens of seconds, once blocked writes return.
- Outage p99 of about 170–235 ms (max about 305 ms) appears equally with a healthy sink, so it is Redis-outage behaviour and not logging.
- No `/livez` probe failed in any cell. No restarts, throttling was at most 0.18 s, and host idle was at least 77 %.
- Rotation: the 30 s outage produced 8.1 MB of message bytes against a 30 MB file cap. At 1,000 degraded requests/s the cap would fill in roughly
  80 s (estimate from about 390 on-disk bytes per line; **eviction was not exercised**).

## Recovery
- After every cell: sink released, Redis restarted (about 2.9 s) where stopped, 1,000 exact redirects, then 1,000 more with 1,000 Redis hits,
  0 Mongo reads and no new failures. Goroutines returned to 15.
- Mongo outage (rep 1 of each cell, not the blocking control): cached redirect exact 308; 50 cold lookups all 503, max 2.003 s; `/readyz` 503 in 2.0 s;
  `/livez` 200. After restore, ready in about 5.9 s and the cold redirect exact. The real json-file cell retained all 51 ERROR lines.
  **This was not run with a full log buffer**: the load backlog had been drained first.
- `scripts/check-dependencies.py`, unmodified, on the unmodified candidate: **PASS**, cleanup completed.

## Limits and departures
- Shared KVM host and generator, 30 s runs, n=3 (diagnostics n=2, control n=1), direct Go, 1 CPU per service. No capacity or SLO claim.
- Sink behaviour was injected through the syslog driver, not by slowing the json-file disk path.
- Slow rates were calibrated as half of the bytes from a 10 s pilot divided by 10 s.
- The sink's WARN counter can double count across small reads (30,144 "warn" for 30,001 lines in slow cells). Completion-line counts are exact. ERROR was not counted by the sink.
- `docker builder du` is unavailable on Dione now, so the before-list of cache IDs was empty. New entries were identified by creation time (64 → 53).
- A 50 RPS qualification smoke and a 200 RPS outage smoke preceded the campaign; both are excluded.
- No failed qualification points occurred, so no extra pairs were run.

## All qualification points
| Run | Q | RPS | p50 | p95 | p99 | drops warm/meas | errors | idle % | k6 cores | app µs/req | GC | reasons |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 01-base-r1000-rep1 | yes | 1000 | 0.223 | 0.295 | 0.359 | 0/0 | 0 | 89 | 0.51 | 134.3 | 10 |  |
| 02-cand-r1000-rep1 | yes | 1000 | 0.225 | 0.302 | 0.369 | 0/0 | 0 | 89 | 0.51 | 138.1 | 12 |  |
| 03-cand-r5000-rep1 | yes | 5000 | 0.197 | 0.317 | 1.495 | 0/0 | 0 | 71 | 1.33 | 108.6 | 57 |  |
| 04-base-r5000-rep1 | yes | 5000 | 0.184 | 0.306 | 0.712 | 0/0 | 0 | 73 | 1.30 | 101.0 | 51 |  |
| 05-base-r8000-rep1 | yes | 8000 | 0.201 | 0.379 | 3.972 | 0/0 | 0 | 60 | 1.85 | 91.7 | 80 |  |
| 06-cand-r8000-rep1 | yes | 8000 | 0.218 | 0.500 | 4.327 | 0/0 | 0 | 58 | 1.94 | 100.0 | 88 |  |
| 07-cand-r11000-rep1 | yes | 11000 | 0.231 | 3.890 | 11.565 | 0/0 | 0 | 47 | 2.45 | 88.5 | 120 |  |
| 08-base-r11000-rep1 | yes | 11000 | 0.215 | 0.972 | 5.362 | 0/0 | 0 | 48 | 2.41 | 85.1 | 107 |  |
| 09-cand-r1000-rep2 | yes | 1000 | 0.231 | 0.313 | 0.401 | 0/0 | 0 | 89 | 0.53 | 140.9 | 12 |  |
| 10-base-r1000-rep2 | yes | 1000 | 0.225 | 0.306 | 0.377 | 0/0 | 0 | 89 | 0.52 | 134.0 | 11 |  |
| 11-base-r5000-rep2 | yes | 5000 | 0.183 | 0.316 | 0.804 | 0/0 | 0 | 73 | 1.29 | 100.3 | 50 |  |
| 12-cand-r5000-rep2 | yes | 5000 | 0.196 | 0.310 | 0.971 | 0/0 | 0 | 72 | 1.31 | 108.7 | 56 |  |
| 13-cand-r8000-rep2 | yes | 8000 | 0.210 | 0.420 | 3.579 | 0/0 | 0 | 59 | 1.86 | 98.1 | 89 |  |
| 14-base-r8000-rep2 | yes | 8000 | 0.198 | 0.346 | 3.147 | 0/0 | 0 | 61 | 1.83 | 91.5 | 80 |  |
| 15-base-r11000-rep2 | yes | 11000 | 0.217 | 1.079 | 5.994 | 0/0 | 0 | 48 | 2.41 | 85.2 | 108 |  |
| 16-cand-r11000-rep2 | yes | 11000 | 0.230 | 4.085 | 12.446 | 0/0 | 0 | 47 | 2.43 | 88.7 | 120 |  |
| 17-base-r1000-rep3 | yes | 1000 | 0.223 | 0.304 | 0.360 | 0/0 | 0 | 88 | 0.51 | 133.2 | 11 |  |
| 18-cand-r1000-rep3 | yes | 1000 | 0.226 | 0.306 | 0.374 | 0/0 | 0 | 88 | 0.52 | 140.0 | 12 |  |
| 19-cand-r5000-rep3 | yes | 5000 | 0.195 | 0.320 | 1.153 | 0/0 | 0 | 71 | 1.33 | 108.3 | 56 |  |
| 20-base-r5000-rep3 | yes | 5000 | 0.185 | 0.310 | 0.954 | 0/0 | 0 | 73 | 1.29 | 101.3 | 50 |  |
| 21-base-r8000-rep3 | yes | 8000 | 0.199 | 0.367 | 4.152 | 0/0 | 0 | 60 | 1.84 | 92.0 | 80 |  |
| 22-cand-r8000-rep3 | yes | 8000 | 0.211 | 0.409 | 4.186 | 0/0 | 0 | 59 | 1.87 | 98.4 | 89 |  |
| 23-cand-r11000-rep3 | yes | 11000 | 0.230 | 3.912 | 11.384 | 0/0 | 0 | 47 | 2.43 | 88.4 | 120 |  |
| 24-base-r11000-rep3 | yes | 11000 | 0.214 | 1.386 | 11.857 | 0/0 | 0 | 49 | 2.39 | 84.5 | 106 |  |

[Per-run CSV](points.csv) · [Study overview and reproduction](../README.md)
