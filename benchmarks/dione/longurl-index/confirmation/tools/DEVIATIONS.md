# Deviations and interpretations

PROTOCOL.md is unchanged (sha256 516e4206aeae5cc7546d744f9a2d3cb8f54ab12b921a1a511a6e94fcbe6789a1).
Items 1-12 were decided BEFORE the measured campaign; pilots under pilot/ are not evidence.

1. Index lifetime: the protocol says the index is created before "the cell" and dropped after it. C1 and C2 are separate cells
   (own warm-up, own cleanup), but the index is built once per (repetition, N, arm) block and dropped after that block's C2;
   for part D it is built once per arm and dropped after D10. This avoids repeated 3M-document index builds; the index is identical.
2. Warm-up read: a server-side full collection read (aggregate $group with $bsonSize over every document) instead of a client cursor,
   because a mongosh itcount() over 3M documents was OOM-killed inside the 1 GiB Mongo container in a pilot (pilot/run-3m-failed-oom*).
3. Seeding: server-side aggregation ($documents/$range/$merge) in 100k chunks, incremental and ascending within a repetition
   (same document shape and types as benchmarks/seed.js, checked by selftest seed_shape_matches_seed_js). Fresh volume per repetition.
4. Host check: before EVERY measured cell (not only every repetition): a 5 s /proc/stat sample must show at least 90% idle, otherwise wait
   (retrying, up to 15 min), then stop and report. Cell validity still uses host idle >= 10% measured over the load window.
5. Part A runs in every repetition (empty database, one HTTP create, getIndexes), then the database is wiped before seeding.
6. Part D needs CACHE_ENABLED=false while other parts use true: after the N=1,000,000 C-cells the app container (only) is recreated with the
   cache off, D runs, then it is recreated with the cache on. These planned recreations are not counted as restarts.
7. CSV: for redirect rows the column ok_200 holds the count of valid 308 responses (status 308 and exact Location). Part names: C1, C2,
   D0-redirect, D10-redirect, D10-create. Extra trailing columns: *_cpu_max, cell_id, start_utc, drain_s.
8. CPU columns are docker-stats CPU% (100 = one full core; each service is limited to 1 core), mean over the load window; maxima in *_cpu_max.
9. Percentiles: C1 from raw per-request latencies (linear interpolation, numpy type 7); C2 and D from the k6 Trend over all responses
   (including 503 and timeouts). k6 client timeout 5 s; C1 client timeout 10 s.
10. Rate limits: CREATE_/REDIRECT_RATE_PER_SECOND and _BURST are all 1000000 (the limiter never rejects). Other app settings are defaults.
11. After every cell the harness waits (max 180 s) for abandoned server-side operations to drain before cleanup (drain_s column).
12. Docker left Mongo's anonymous /data/configdb volume behind after "compose down --volumes" in one pilot run. That volume (created by this
    project's Mongo container, absent from the baseline) was removed by ID. Teardown now also removes volumes mounted by this project's containers.

Pre-freeze harness fixes: relative-path bug in the k6 invocation; JSON.stringify of Long values in serverStatus; warm-up OOM (item 2);
anonymous-volume cleanup (item 12). The first small pilot and the first 3M pilot failed on these and are kept as pilot/run-failed1* and pilot/run-3m-failed-oom*.

## During/after the measured campaign
- No deviation occurred during the campaign (3 repetitions, 78 CSV rows, 0 invalid cells, no host-busy waits). Harness files were unchanged from the frozen hashes (harness-frozen.sha256; bench.py 795889f4..., load.js 6e6bdc12..., analyze.py e73b6d21...).
- Cleanup: my project's image (smallchop-local-benchmark-longurl-app) did not exist before and was removed; no base images were pulled. Docker build cache grew (60 -> 70 entries, 2.88 -> 3.44 GB, see after/df.txt): builder prune is forbidden for this task, so it was left.
- Evidence copies have the documented disposable example credentials (deploy/env/local.env.example) and the Dione login path scrubbed from lifecycle logs; benchmark.env files were not copied.
