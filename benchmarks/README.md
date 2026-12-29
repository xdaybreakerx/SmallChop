# Application redirect benchmarks

This suite sends GET requests to `/r/{code}` on a local HTTP origin at a fixed rate.
Every response must be a **308 with the exact expected Location**. Redirects are never
followed. Requests cycle evenly through a known set of links.

## Requirements and quick run

You need macOS or Linux with:

- Python 3.10+
- Docker with Compose **2.24.4+**
- **k6 2.3.0**, pinned in [.k6-version](.k6-version). Download it from the
  [official release](https://github.com/grafana/k6/releases/tag/v2.3.0) and verify its
  published checksum.

The runner checks the k6 version and turns off usage reporting. You don't need a cloud
account or root environment files.

Run the full comparison from the repository root:

```sh
python3 benchmarks/suite.py --k6 /path/to/k6
```

This builds one app image, starts a fresh Compose project and seeds 1,000 fixed links. It
compares MongoDB alone (`mongo-only`) with MongoDB plus a warm Redis cache (`mongo-redis`):

- **Rates:** 100, 500 and 1,000 offered requests/second
- **Runs:** three repetitions of 30 seconds for each rate and mode
- **Order:** the mode that runs first alternates across repetitions and rates

Each point starts a fresh app process from the same image. The suite requests every link
once, then runs a separate five-second warm-up at the offered rate. This warms MongoDB in
both modes. Expect about 9 minutes of measurement, plus build, startup and warm-up time.

For a short integration check:

```sh
python3 benchmarks/suite.py --check --k6 /path/to/k6
```

This uses 64 links at 20 and 40 requests/second, with two repetitions of two seconds. It
checks that the suite works and redirects are correct. Don't quote its latency figures. CI
runs it with the harness and qualification tests, without a performance threshold.

### Isolation and limits

The suite uses temporary example credentials, a loopback port, its own MongoDB volume and the
`smallchop-local-benchmark` project. It refuses to reuse existing resources, and a local lock
prevents two runs from sharing a project. Cleanup removes only what the suite created, even
after a failure.

Run one suite at a time per Docker engine. Its proxy subnet, `172.30.83.0/29`, must not
overlap another Docker or VPN network.

The [Compose override](compose.yml) sets these limits. Redis runs in both modes.

| Service | CPU | Memory | Cache limit |
| --- | ---: | ---: | --- |
| App | 1 | 512 MiB | |
| MongoDB | 1 | 1 GiB | 0.25 GiB WiredTiger cache |
| Redis | 1 | 256 MiB | 128 MiB `maxmemory`, no eviction |
| Caddy | 1 by default | 256 MiB | |

The suite raises the redirect rate limit and burst so they don't affect the test. Both are set
to 10× the highest offered rate or 2× the number of links, whichever is greater. Each point
records the values used. The app's normal defaults do not change.

### Options

| Option | Effect |
| --- | --- |
| `--ingress direct` | Bypasses Caddy and publishes the Go app on the loopback port, using [direct.yml](direct.yml) |
| `--caddy-cpus 2` | Raises Caddy's CPU limit. Cannot be combined with `--ingress direct` |
| `--mode mongo-only` or `--mode mongo-redis` | Runs one mode. The default, `both`, is needed for paired comparisons |
| `--vus` | Sets the fixed number of k6 virtual users. The default is 100 |

By default only Caddy publishes a port. Neither ingress mode publishes a database port. The
suite checks Docker's CPU limits at startup and at every measured point.

To set your own rates or run longer:

```sh
python3 benchmarks/suite.py --k6 /path/to/k6 \
  --rates 100 250 500 1000 2000 --duration 60 --warmup 10 \
  --repetitions 3 --dataset 1000 --vus 200
```

See the [Dione qualification runs](qualification.md) for worked commands, failed runs and the
limits of their conclusions.

### Failed runs

Warm-up and measurement use separate k6 processes and container samples. The report lists
their dropped iterations separately. A failure in either phase stays in the evidence and
disqualifies that point.

An error after stack startup begins stops the suite but still writes an incomplete report.
The suite exits with zero only when every planned point qualifies. A nonzero exit means the
evidence failed or is incomplete; the service itself may be fine. Read the report before
changing the rate or number of virtual users.

## Individual existing-app workload

Use `run.py` to test an app that is already running. First create links in your disposable
local app. Then put their codes and destinations in a JSON array like
[fixtures.example.json](fixtures.example.json). The harness does not create the links for you.
Keep private fixture files in the ignored `benchmarks/results/` directory.

```sh
python3 benchmarks/run.py \
  --k6 /path/to/k6 \
  --target http://127.0.0.1:8080 \
  --fixtures /path/to/fixtures.json \
  --label local-smoke --rate 5 --duration 10 --vus 5
```

The target must be a loopback HTTP origin. The default of 5 requests/second is below the app's
normal redirect limit. For higher rates, raise the limit for the benchmark and record the
change. A 429 counts as a failure. The runner removes `K6_*` variables from the environment so
they cannot change the recorded configuration.

Results go to a new `benchmarks/results/<UTC timestamp>/` directory. Use
`--output /path/to/new-directory` to choose another. Existing directories are refused.

- `run.json`: workload, label, k6 version, harness revision and whether it had uncommitted
  changes, script hash, timestamps, exit code and generator CPU time. The harness revision
  does **not** identify the running app's revision.
- `fixtures.json`: the exact links used.
- `summary.json`: k6 metrics, latency percentiles, redirect checks, thresholds, and counts of
  429s, 5xx responses and transport errors.
- `console.log`: k6 output, including scheduling warnings.
- `resources.jsonl`: Docker CPU, memory and network samples when the suite supplies container
  IDs. These are snapshots, not averages, and short runs may have few or none.
  `resources.log` holds errors from the sampler.

A zero exit requires at least one successful redirect, every redirect correct, no HTTP failures
and no dropped iterations. There is no latency threshold.

Use `successful_redirect_duration` for the latency of correct responses, because
`http_req_duration` also includes errors. Read it alongside `successful_redirects`,
`rate_limited_redirects`, `server_error_redirects` and `transport_errors`.

Dropped iterations mean k6 did not send the offered rate, so the run cannot be compared with
others at that rate. The cause can be slow responses, too few virtual users or a busy generator.

## Check the harness

```sh
python3 benchmarks/check-harness.py --k6 /path/to/k6
python3 -m unittest discover -s benchmarks -p 'test_*.py' -v
```

The first command runs the real k6 script against a temporary Python server on a random
loopback port. It checks that:

- Destinations match exactly, including escaping and fragments, and are never fetched.
- A wrong Location, wrong status, 429, 503, timeout or dropped iteration causes a nonzero exit.
- Invalid input is rejected and existing output is not overwritten.

The second runs the qualification and isolation unit tests. Neither runs the app or measures
MongoDB or Redis performance. Add `--output /path/to/new-directory` to the first command to
keep its evidence.

## Mongo-only versus Mongo-plus-Redis comparison

`suite.py` sets `CACHE_ENABLED=false` for `mongo-only`, which skips the Redis startup check,
reads and fills. It sets `true` for `mongo-redis`. In `run.py`, `--label` is only a note and
never configures the app.

The suite reads backend counters before and after each measurement to confirm which path the
requests took. A point qualifies only if the counters match:

| Per HTTP request | `mongo-only` | `mongo-redis` |
| --- | ---: | ---: |
| Reads of the MongoDB `urls` collection, adjusted | 1 | 0 |
| Redis GETs and hits | 0 | 1 |
| Redis misses and SETs | 0 | 0 |

Both modes also require correct redirects, no HTTP failures or dropped iterations, and no
counter reset or restart. Wrong counters disqualify a point even when every redirect is correct.

**MongoDB counts** come from
[`$collStats`](https://www.mongodb.com/docs/manual/reference/operator/aggregation/collstats/).
Each `$collStats` call counts as one collection read, so the suite subtracts exactly one: the
read made by the "before" snapshot. It confirms this adjustment before applying load and keeps
the raw snapshots. It also reads an unrelated collection to show that only MongoDB's global
counter changes. That global find counter is diagnostic only, because it can include internal
maintenance and other collections. Any unexpected read of `urls` disqualifies the point.

**Redis counts** come from [INFO](https://redis.io/docs/latest/commands/info/) and cover the
whole instance. Use the suite's own instances, never a shared database or cache.

No counter probes run during the measurement. Container health checks use pings and `/livez`,
which do not read the collection.

## Results and interpretation

A full run writes to an ignored `benchmarks/results/suite-<timestamp>/` directory:

- `suite.json`: plan, qualification results and reasons, source revision and whether it had
  uncommitted changes, app source hash, image IDs and limits, fixture hash, and Docker and
  generator details.
- `seed.json` and `fixtures.json`: the seeded links and actual MongoDB indexes.
- `counter-calibration.json`: the raw snapshots behind the MongoDB read adjustment.
- One directory per point: the workload output, `backend.json` counter snapshots,
  `application.json` with non-sensitive settings and image IDs, and the app process's `app.log`.
  Separate `*-warmup/` directories are excluded from measurements.
- `comparison.json` and `comparison.md`: median, minimum and maximum run p95 and successful
  requests/second for each rate and mode. The median paired p95 change appears only where every
  repetition qualifies.
- `lifecycle.log`: stack build, startup and cleanup output.

Rebuild the report without rerunning the stack:

```sh
python3 benchmarks/report.py /path/to/suite-output
```

When reading or quoting results:

- The median run p95 is **not** a percentile over all requests pooled together.
- Successful requests/second is valid completions divided by the configured duration. Requests
  still in flight at the end may finish during the grace period and are counted.
- The highest qualified rate is the highest one tested, not maximum capacity. The suite sets no
  latency target.
- A warm-cache result says nothing about cold or mixed traffic, and Redis may not improve every
  workload.
- Harness checks against the mock server are not performance results.
- The host and load generator share resources, and the suite cannot remove that effect. Use
  longer runs on a quiet host before publishing figures.
- Commit and review the app first, so the evidence points to reproducible code.
- Keep failed points and resource data when discussing saturation.
- Keep the older wrk results separate, because they used a different method.

The k6 script uses the
[constant-arrival-rate executor](https://grafana.com/docs/k6/latest/using-k6/scenarios/executors/constant-arrival-rate/),
[redirect controls](https://grafana.com/docs/k6/latest/using-k6/http-requests/#follow-redirects),
[thresholds](https://grafana.com/docs/k6/latest/using-k6/thresholds/), so failed checks affect the
exit code, and a
[custom summary](https://grafana.com/docs/k6/latest/results-output/end-of-test/custom-summary/).
