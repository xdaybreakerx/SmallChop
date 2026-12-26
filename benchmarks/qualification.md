# Redirect qualification on Dione

At 11,000 offered requests per second, every 30-second direct Go measurement
with warm Redis completed without dropped iterations. Only three of six points
qualified. The difference was visible in the five-second warm-ups.

## Reproduce the workloads

Run from a clean checkout with the [suite prerequisites](README.md). Use a quiet
host and an empty output directory for each invocation. These runs used the
benchmark code at `4a3cfee`, k6 2.3.0, Docker 29.1.3 and Linux x86-64 with eight
logical CPUs and 15.5 GiB available to Docker. The generator shared the host with
the services. We recorded host activity with `vmstat -t 2`. Each suite rebuilt the
app from the same source, seeded 1,000 mappings and used uniform loopback HTTP.
Go, MongoDB and Redis each had a one-CPU quota. Only the proxy quota varied.

```sh
# High-rate diagnostic. Continue to the next command even if qualification fails.
python3 benchmarks/suite.py --ingress direct --mode mongo-redis --rates 11000 --vus 500 --duration 30 --repetitions 3
python3 benchmarks/suite.py --ingress direct --mode mongo-redis --rates 11000 --vus 1000 --duration 30 --repetitions 3

# Matched backend comparisons, alternating which backend runs first.
python3 benchmarks/suite.py --ingress direct --rates 5000 --vus 500 --duration 30 --repetitions 3
python3 benchmarks/suite.py --caddy-cpus 2 --rates 5000 --vus 500 --duration 30 --repetitions 3
python3 benchmarks/suite.py --caddy-cpus 1 --rates 5000 --vus 500 --duration 30 --repetitions 3
```

The suite checks every 308 and exact Location. Each measured redirect must
correspond to one calibrated URL collection read in Mongo-only mode or one
Redis hit and zero Mongo reads in cached mode. Errors and dropped iterations
in either phase disqualify the point. Failed points remain in the evidence.
The suite does not impose a latency objective.

## Why warm-up matters

| Fixed k6 virtual users | Warm-up drops by run | Measurement drops | Qualified | Measured p95 range (ms) |
| ---: | --- | ---: | ---: | ---: |
| 500 | 183, 81, 84 | 0 | 0/3 | 0.759–0.806 |
| 1,000 | 0, 0, 0 | 0 | 3/3 | 0.882–1.117 |

The first 500-user invocation lost its SSH output stream after saving two
points. Cleanup completed. We preserved that incomplete report and ran the
third point in a fresh stack. The table counts individual observations.
The failed measurements' latency range is diagnostic only.

All three affected warm-up console logs reported 500 active virtual users and
no capacity for another iteration. At 11,000 arrivals/s, 500 slots provide about
45 ms of concurrency headroom if all slots stay occupied. Peak warm-up iteration
durations reached 65–87 ms. Peaks alone cannot establish how many overlapped.
The warning is stronger evidence than a periodically sampled active-user gauge.

Each phase starts a separate k6 process. The warm-up primes the service but
does not preserve client connections for measurement. Doubling the fixed
budget eliminated drops in these repeats. It also changes generator resource
use. The experiment did not isolate connection setup, service scheduling or
generator contention as the cause of the transient delay. Keep the warm-up
gate and record the VU budget alongside any throughput claim.

## Matched ingress runs at 5,000 offered requests/s

Values are median run p95 in milliseconds with the range of qualified runs.
Each cell includes the number of qualifying repetitions. The table does not pool requests.

| Ingress | Mongo-only | Warm Redis |
| --- | --- | --- |
| Direct Go | 9.825 (8.956–11.108), 3/3 | 0.314 (0.310–0.315), 3/3 |
| Caddy, two CPUs | 17.490 (17.396–17.584), 2/3 | 0.560 (0.544–0.568), 3/3 |
| Caddy, one CPU | 20.420 (18.550–22.289), 2/3 | 1.782 (1.508–2.048), 3/3 |

Both Caddy configurations lost the third Mongo-only repetition. With two
CPUs, k6 dropped 7,745 iterations and p95 reached 72.362 ms. With one CPU,
it dropped 27,766 and p95 reached 273.210 ms. Every completed request in
those two measurements redirected correctly. The original report grouped
nonzero k6 exits with HTTP failures. Check the separate counters in
`suite.json` when reading that revision. Neither proxy comparison qualifies
for a paired latency reduction.

We ran the ingress configurations sequentially. The common third-repetition
failure warrants caution about test order and shared-host effects. These
observations do not establish a proxy-specific cause, production capacity or
a sustainable maximum. Earlier exploratory sweeps selected the rates here.
They used different durations and are excluded from this table.

For verification, preserve each output directory and regenerate its report
with `python3 benchmarks/report.py PATH`. Inspect the warm-up console warning,
k6 summaries, Docker samples and measured backend deltas alongside the report.
All six invocations recorded successful resource cleanup.
