# What did observability cost?

At 11,000 offered redirects/s, logging every completion pushed the Go app close to its one-CPU limit. Sampling routine completions and consolidating failures reduced the overhead. **The revised app still failed the latency criteria at 5,000 and 11,000 RPS.**

Each row compares the same baseline (`623ea22`) with a candidate measured during that session. Values are medians of three qualifying runs per revision at 11,000 RPS, in milliseconds.

| Session | Candidate | Baseline p95 | Candidate p95 | Baseline p99 | Candidate p99 |
| --- | --- | ---: | ---: | ---: | ---: |
| [Initial qualification](initial/REPORT.md) | Full logging `54fe7d3` | 0.844 | 9.142 | 6.187 | 18.401 |
| [Diagnostic rerun](diagnosis/REPORT.md) | Full logging `54fe7d3` | 1.009 | 15.311 | 6.812 | 26.040 |
| [Final qualification](final/REPORT.md) | Sampled logging `caa8b99` | 1.079 | 3.912 | 5.994 | 11.565 |

The baseline varied between sessions. Use the paired baseline in each row to judge the cost. The [experimental variants](diagnosis/attribution.md) isolate JSON encoding and output costs. The [run tables](diagnosis/tables.md) include both discarded points and their replacements. The experimental [sampling patch](diagnosis/patches/sample.patch) predates the final implementation.

## How to read the results

Dione was an eight-vCPU Linux VM shared by k6 and the services. Each run used direct Go ingress, warm Redis, 1,000 virtual users, 1,000 mappings, five seconds of warm-up and 30 seconds of measurement. The comparisons alternate revisions. These short runs do not establish production capacity.

A run qualified for comparison only after checking redirect correctness, drops, backend counters and generator headroom. A qualified run can still show a regression. The [initial protocol](initial/tools/PROTOCOL.md) and [final protocol](final/tools/PROTOCOL.md) flag p95 increases exceeding both 10% and 0.10 ms, or p99 increases exceeding both 20% and 0.25 ms. The [diagnostic protocol](diagnosis/tools/PROTOCOL.md) separates attribution from qualification.

At 5,000 and 8,000 RPS the final p95 increases were 0.007 and 0.053 ms. At 5,000 RPS the p99 increase of 0.349 ms crossed both limits. At 11,000 RPS both percentiles failed. All 24 final points qualified, and CPU per request rose 4–7%.

In two separate diagnostic runs with Redis down and a stalled syslog receiver, all 60,002 redirects returned the expected destination. About 48% of completion warnings were lost. Docker's non-blocking buffer trades log delivery for responsiveness. See [operational limits](../../OPERATIONS.md#log-rotation-and-overload).

## Recheck or reproduce

The [initial](initial/points.csv), [diagnostic](diagnosis/points.csv) and [final](final/points.csv) CSVs retain per-run percentiles in milliseconds, CPU in microseconds per request, backend counts and exclusions. Group qualified rows by offered rate and variant (in the run name), then take the median of each percentile column. Experimental rows identify their source revision before patching. Reports omit host housekeeping, raw logs, binaries and machine-specific paths. Protocols retain their original wording and refer to the checkout state at measurement time.

For a fresh run use a disposable Linux VM with Docker Compose, cgroup v2, Python 3, Git, curl and GNU coreutils. The tools collect host and Docker statistics and deliberately interrupt dependencies in test projects. Use a fresh working directory outside this checkout for each campaign. Keep the experimental diagnostics off live services.

1. Fetch the original PR history if needed (`git fetch origin refs/pull/21/head`). From a clone containing both candidate revisions, create a bundle with `git bundle create /absolute/path/to/study/repo.bundle HEAD` from a checkout descended from both candidates. If using a squash merge, use the fetched PR head instead of main.
2. Copy the chosen session's tools and any patches into that directory. For diagnosis or final qualification, run `bash tools/setup.sh` then `bash tools/run-all.sh` there. The diagnostic Go fixture uses a .txt suffix to keep it outside normal Go builds. Check each stage's exit records and logs before interpreting results.
3. For the initial comparison, clone the bundle twice as `base` and `cand`, check out `623ea22` and `54fe7d3` respectively, create `tmp/` and install k6 2.3.0 at `k6/k6`. Run `python3 tools/campaign.py "$PWD"` then `python3 tools/analyze.py results .`.
4. Keep failed points. Verify project cleanup and inspect remaining images and build cache before discarding the VM.
