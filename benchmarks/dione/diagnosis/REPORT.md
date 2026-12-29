# SmallChop #39: completion-logging overhead and output backpressure (Dione)

Baseline `623ea2296eda741fe391be46d9c396656b65b459`, candidate `54fe7d317b214a8d85ff87adc5f7a159aef3bfd2`.
Measured 2026-12-28 about 20:40–22:25 UTC (Dione clock). Protocol declared before measuring: [protocol](tools/PROTOCOL.md).
Experimental builds (`patches/`) are temporary, for diagnosis only.

## Conclusions
1. **#38 reproduced.** Stock candidate vs baseline: 8k p95 0.334→0.579 ms, p99 2.96→4.95, app CPU +27 %; 11k p95 1.01→15.3 ms, p99 6.81→26.0, 5.8 s throttled.
2. **The completion log explains most of it.** At 8k: +19.2 of +23.3 µs app CPU/request, +0.24 of +0.25 ms p95, +1.8 of +2.0 ms p99.
   At 11k (CPU-quota bound): +13.0 of +14.3 ms p95, +16.4 of +19.2 ms p99. JSON encoding and writing each contribute.
3. **Slow log output blocks clients while the handler histogram stays flat.** Also blocks `/livez`, and goroutines and memory grow.
4. **Docker non-blocking mode protects clients but drops lines silently once its buffer fills.** It does not reduce normal-load overhead.
5. **Sampling recovers most overhead but breaks the documented "every request has a completion log" guarantee** (recovery suite fails).

## Attribution (3 runs per cell, serial, rotated order; medians)
| Step | 8k app µs/req | 8k p95 ms | 8k p99 ms | 11k app µs/req | 11k p95 ms | 11k p99 ms |
|---|---|---|---|---|---|---|
| other candidate changes (base→noid) | +1.3 | +0.02 | +0.52* | +1.9 | +0.46 | +1.6 |
| request ID | +1.1 | −0.01 | +0.14 | +0.8 | +0.02 | −1.2 |
| metrics | +1.7 | −0.01 | −0.46* | +2.7 | +0.81 | +2.4 |
| JSON encoding (to discard) | +7.7 | +0.02 | +0.57* | +3.2* | +2.9* | +4.1* |
| write + Docker ingestion | +11.5* | +0.22* | +1.22* | +0.8* | +10.1* | +12.3* |
| **completion log total** | **+19.2*** | **+0.24*** | **+1.8*** | **+4.0*** | **+13.0*** | **+16.4*** |

`*` = the two configurations' per-run ranges do not overlap. With n=3 this is a weak screen (the −0.46 ms "metrics" p99 is noise, not a benefit).
Step medians need not add to the total. Paired same-repetition CPU differences ([paired differences](attribution.md)) agree at 8k:
ID +2.7, metrics +1.6, encoding +8.0, write +10.9, other +0.8. CPU/request at 11k is compressed by the 1-CPU quota.

Host CPU outside the app quota: the log adds about 27–35 µs/request in dockerd and 13–16 in containerd.
Microbenchmark of the middleware alone (median of 5): ID +~450 ns, 6 allocs, 464 B; metrics +~310 ns, 1 alloc;
completion log encoding +~1.3 µs, 7 allocs, 81 B. (It discards output, so `discard` and `cand` are identical there by construction.)

**Removing the log does not fully restore baseline at 11k.** `nolog` still breaches p95/p99 thresholds (p95 2.29 vs 1.01 ms), and even `noid`
breaches them. Those smaller steps have overlapping ranges, so they are **not attributed**.

## Mitigations under normal output (stock code except `sample`)
| Config | 8k p95 / p99 / µs | 11k p95 / p99 / µs | Log on disk per run, 8k / 11k |
|---|---|---|---|
| base | 0.33 / 2.96 / 86.6 | 1.01 / 6.8 / 80.7 | ~0.05 MB |
| cand (default) | 0.58 / 4.95 / 109.9 | 15.3 / 26.0 / 90.1 | 88 / 121 MB, unbounded |
| sample 1/100 | 0.36 / 3.90 / 91.6 | 2.7 / 9.2 / 88.2 | not comparable |
| rotation 10m×3 | 0.64 / 4.97 / 109.2 | 19.1 / 29.3 / 89.7 | 28 / 21 MB (cap 30) |
| non-blocking 4m | 0.52 / 4.37 / 109.8 | 12.0 / 22.4 / 89.3 | 88 / 121 MB |

Rotation and non-blocking differences from default are all unresolved (overlapping ranges), apart from GC counts under rotation,
which are **invalid**: they are read from the rotated log. The same applies to its retained line counts.

## Backpressure (1,000 offered RPS, 30 s; private unix-socket syslog sink; 3 runs, stall 2)
Sink rate "slow" = 127 KB/s, half the calibrated normal 255 KB/s.

| Cell | successful/handled | errors / drops | client p95 / p99 (successes) | goroutines / blocked in slog | RSS MB | /livez probes failed | lines delivered |
|---|---|---|---|---|---|---|---|
| normal | 30001/30001 | 0 / 0 | 0.36 / 0.45 ms | 1,016 / 0 | 54 | 0 of 14 | all |
| slow, blocking | ~20,875/23,490 | ~2,612 / ~6,510 | 857 / 2,795 ms | 3,000–3,200 / 2,000–2,200 | 86–105 | 2–3 of ~12 | all handled |
| slow, non-blocking | 30001/30001 | 0 / 0 | 0.35 / 0.43 ms | 1,016 / 0 | 54 | 0 | all (buffer had not yet overflowed) |
| sample, slow | 30001/30001 | 0 / 0 | 0.32 / 0.40 ms | 1,016 / 0 | 54 | 0 | 1 % by design |
| stall, blocking | 5663/13976 | 8313 / ~16,024 | 0.4 / 0.5–1.0 ms (all requests p95 3 s timeout) | 9,023 / 8,323 | ~230 | 7 of 10 | all, after release |
| stall, non-blocking | 30001/30001 | 0 / 0 | 0.35 / 0.45 ms | 1,016 / 0 | 54 | 0 | **~19,790/30,001 (34 % lost)** |

- Handler mean stayed 0.07–0.09 ms and estimated p99 within the first (≤0.25 ms) bucket in every cell, including stalls.
- Peak stall dump: 8,007 goroutines waiting on the slog handler mutex inside `Observer.HTTP` (the rest of the blocked ones similar); one writer holds it.
- Goroutines exceed the 1,000 VUs because timed-out clients reconnect while old handlers stay blocked. Growth was still continuing when load ended,
  so memory is bounded only by load duration and the container limit.
- The slow non-blocking run only shows the buffer absorbing a ~3.8 MB backlog; a slightly longer overload would drop lines.
- Native path held everywhere: one Redis hit per handled request, no Mongo reads, no restarts, throttling negligible.

## Recovery suite (`scripts/check-dependencies.py`, unmodified)
| Build | Result |
|---|---|
| stock candidate, default logging | **PASS**, all 8 phases, 31 correlated logs |
| stock candidate + rotation + non-blocking in Compose | **PASS** (no backpressure applied during the suite) |
| sample build | **FAIL** as predicted: `/livez: missing/mismatched request log` in `mongo_recovery` |

The sample build's diagnostics show 404s, 503s and the warned 308 still logged with request IDs.

## Operational mitigation (proposal only; nothing applied)
- Set per-service `logging`: `json-file`, `max-size`, `max-file`, `mode: non-blocking`, `max-buffer-size`.
  Accept and document that overload **drops lines indiscriminately, including errors and warnings**, so correlation is then best-effort.
  If complete logs matter more than availability, keep blocking mode and monitor client-side latency and timeouts.
- Rotation alone bounds disk, not latency. Size it by traffic: about 313 bytes/request on disk, so 30 MB holds roughly 96k requests
  (about 12 s at 8k RPS, 16 min at 100 RPS).
- Do not rely on the handler duration histogram to detect this. Alert from outside the app.
- Sampling or a verbosity switch would need an agreed change to the correlation guarantee and the recovery suite. Errors are all kept,
  so a flood of 404s or other errors would not be sampled down.
- No async logger is justified by this work alone; if proposed, #39's bounded-buffer, drop-count, shutdown and test requirements apply.

## Failed points and departures
- 2 of 56 points failed and are kept: `28.cand-rot.r11000.rep2` (186 drops) and `52.nolog.r11000.rep3` (42 drops), both insufficient-VU. Each got one extra run.
- Repetition 3 at 8k ran about 7 % higher CPU in every configuration; interleaving spreads this across cells.
- Raw app logs (about 1 GB) were reduced to counts and excerpts on the host; log and gctrace lines duplicated in `lifecycle.log` were removed after retrieval.

## Limits
- Slow output was injected through Docker's syslog driver on a unix socket, not by slowing the `json-file` disk path. Same container stdout
  pipe and daemon copier, different driver. Slow-disk behaviour with rotation was not tested.
- The backpressure build adds a loopback pprof listener to the stock candidate; sampling every 2 s used `docker exec` inside the app's quota.
- Shared KVM host and load generator, 30 s runs, n=3 (stall n=2), direct Go and warm Redis only. No 1k/5k attribution, no sustained-overload
  run for sampling or non-blocking mode, no production capacity or SLO claim.
- Experimental builds attribute cost; they are not reviewed changes.

[Per-run CSV](points.csv) · [Study overview and reproduction](../README.md)
