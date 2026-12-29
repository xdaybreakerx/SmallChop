# What did observability cost?

At 11,000 offered redirects/s, logging every completion pushed the Go app close to its one-CPU limit. Logging only a sample of routine requests, and one event per failed request, reduced the overhead. **The revised app still failed the latency criteria at 5,000 and 11,000 RPS.**

Each row compares the same baseline (`623ea22`) with a candidate measured in the same session. Values are medians of three qualifying runs per revision at 11,000 RPS, in milliseconds.

| Session | Candidate | Baseline p95 | Candidate p95 | Baseline p99 | Candidate p99 |
| --- | --- | ---: | ---: | ---: | ---: |
| [Initial qualification](initial/REPORT.md) | Full logging `54fe7d3` | 0.844 | 9.142 | 6.187 | 18.401 |
| [Diagnostic rerun](diagnosis/REPORT.md) | Full logging `54fe7d3` | 1.009 | 15.311 | 6.812 | 26.040 |
| [Final qualification](final/REPORT.md) | Sampled logging `caa8b99` | 1.079 | 3.912 | 5.994 | 11.565 |

The baseline varied between sessions, so compare each candidate only with the baseline in its own row.

The [experimental variants](diagnosis/attribution.md) separate the cost of JSON encoding from the cost of writing logs. The [run tables](diagnosis/tables.md) include both discarded points and their replacements. The experimental [sampling patch](diagnosis/patches/sample.patch) predates the final implementation.

## How to read the results

Dione was an eight-vCPU Linux VM shared by k6 and the services. Each run called the Go app directly with a warm Redis cache, 1,000 virtual users and 1,000 links. It had five seconds of warm-up and 30 seconds of measurement. Baseline and candidate runs alternated. These short runs do not establish production capacity.

A run **qualified** only if its redirects were correct, k6 dropped no iterations, the backend counters matched and the load generator had CPU to spare. A qualified run can still show a regression.

The [initial](initial/tools/PROTOCOL.md) and [final](final/tools/PROTOCOL.md) protocols flag a latency regression when both limits for a percentile are exceeded:

| Percentile | Relative increase | Absolute increase |
| --- | ---: | ---: |
| p95 | More than 10% | More than 0.10 ms |
| p99 | More than 20% | More than 0.25 ms |

The [diagnostic protocol](diagnosis/tools/PROTOCOL.md) looks for causes and is separate from qualification.

All 24 final runs qualified:

- **5,000 RPS:** p99 rose 0.349 ms and crossed both limits. p95 rose 0.007 ms.
- **8,000 RPS:** p95 rose 0.053 ms, within the limits.
- **11,000 RPS:** p95 and p99 both failed.
- **CPU per request:** rose 4–7% across the tested rates.

In two separate diagnostic runs with Redis down and a stalled syslog receiver, all 60,002 redirects returned the expected destination, but about 48% of completion warnings were lost. Docker's non-blocking buffer keeps the app responsive by dropping logs when it fills. See [log rotation and overload](../../OPERATIONS.md#log-rotation-and-overload).

## Recheck or reproduce

The [initial](initial/points.csv), [diagnostic](diagnosis/points.csv) and [final](final/points.csv) CSVs hold the per-run percentiles in milliseconds, CPU in microseconds per request, backend counts and exclusions. To recheck a median, group the qualified rows by offered rate and variant (in the run name), then take the median of each percentile column.

Rows for experimental builds give the source revision before patching. The reports leave out host housekeeping, raw logs, binaries and machine-specific paths. The protocols keep their original wording and describe the checkout at the time of measurement.

For a fresh run, use a disposable Linux VM with Docker Compose, cgroup v2, Python 3, Git, curl and GNU coreutils. The tools collect host and Docker statistics and deliberately interrupt dependencies in test projects. Never run the experimental diagnostics on a live service.

1. Create an empty working directory outside this checkout for each session. From a checkout whose history contains both candidate revisions, run `git bundle create /absolute/path/to/study/repo.bundle HEAD`. If your history lacks them, run `git fetch origin refs/pull/21/head` and check out `FETCH_HEAD` first.
2. Copy the chosen session's `tools/` and any `patches/` into that directory.
3. Run the session from that directory:
   - **Diagnosis or final:** run `bash tools/setup.sh`, then `bash tools/run-all.sh`.
   - **Initial:** clone the bundle twice, as `base` and `cand`, and check out `623ea22` and `54fe7d3` respectively. Create `tmp/` and install k6 2.3.0 at `k6/k6`. Run `python3 tools/campaign.py "$PWD"`, then `python3 tools/analyze.py results .`.
4. Check each stage's exit records and logs before interpreting results. Keep failed points.
5. Confirm that the test projects were cleaned up, and inspect remaining images and build cache before discarding the VM.

The diagnostic Go benchmark has a `.txt` suffix so normal Go builds ignore it.
