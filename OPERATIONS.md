# Operating SmallChop

The Compose application has two HTTP listeners. Caddy forwards application traffic to port 8080. Metrics use port 9090, with no published Compose port or Caddy route. A collector on the backend network can scrape `http://app:9090/metrics`; an ordinary public `/metrics` request returns 404.

## Health and dependency contract

| Endpoint | Meaning | Dependency work |
| --- | --- | --- |
| `GET /livez` | 200 while the process can serve HTTP | None |
| `GET /readyz` | 200 when required MongoDB is reachable; otherwise 503 | One Mongo ping bounded by the smaller of `MONGO_TIMEOUT`/`REQUEST_TIMEOUT` and the caller's context |
| `GET :9090/metrics` | Prometheus text exposition | None |

Health endpoints also accept HEAD and return `Cache-Control: no-store`. Other methods return 405. Redis is optional: its failure does not make readiness false. MongoDB is required for creation and cold redirects. A previously cached redirect can succeed even when aggregate readiness is 503. Local Compose checks liveness; Docker's health status does not claim database readiness. MongoDB is still required at app startup. Avoid restarting a healthy app solely because a dependency is unavailable.

The production Caddyfile returns 404 for `/readyz` because each request pings MongoDB and is not rate limited. Probe `http://app:8080/readyz` from the backend network instead. `/livez` stays public, and local Caddy forwards both.

If required MongoDB startup fails, the app logs a fixed `reason` and exits: `authentication`, `dns`, `connection`, `timeout`, `invalid_configuration` or `unknown`. Raw driver errors are omitted because they can contain the connection string.

With the local stack running:

```sh
curl -i http://127.0.0.1:8080/livez
curl -i http://127.0.0.1:8080/readyz
scripts/local.sh metrics
scripts/local.sh logs
```

Use your configured `LOCAL_HTTP_PORT` if it differs from 8080. The metrics command scrapes from inside the app container in the selected local project.

## Metric semantics

| Metric | Labels | Meaning |
| --- | --- | --- |
| `smallchop_http_requests_total` | `route`, `method`, `status_class` | Completed application requests, including limiter rejections and health checks |
| `smallchop_http_request_duration_seconds` | Same | Histogram covering application handler/limiter/dependency time; excludes network transit and completion-log emission |
| `smallchop_cache_reads_total` | `outcome`: hit/miss/error | Actual cache lookups; an empty cache miss is not a dependency error |
| `smallchop_cache_fills_total` | `outcome`: success/error | Fill attempts after successful authoritative reads |
| `smallchop_dependency_failures_total` | `dependency`, `operation` | Failed app operations: Redis get/set, Mongo find/save/ping; absent mappings are excluded |

Cache-disabled mode performs no cache lookups or fills. Mongo save represents the handler's save operation, which may involve several driver commands. These are application counters, not driver retries, server command counts, or per-link access counts. A failed cache get followed by a failed fill produces two distinct failed operations. Caller cancellation can also fail a dependency operation; a counter alone does not prove a server outage.

All metrics reset when the application process restarts. Use counter rates/increases rather than comparing values across restarts. Route labels use `/r/{code}`, `/shorten`, `/`, `/livez`, `/readyz` or `unmatched`. Unknown methods collapse to `other`; status labels are classes such as `3xx`. No URL, short code, IP, request ID or error text is a metric label. Scrapes are not counted as application requests.

Example queries for a Prometheus collector scraping the metrics listener:

```promql
# Redirect cache hit fraction; undefined when no cache reads occur.
sum(rate(smallchop_cache_reads_total{outcome="hit"}[5m]))
/ sum(rate(smallchop_cache_reads_total[5m]))

# Redis operation failures, separately from successful HTTP fallback.
sum by (operation) (rate(smallchop_dependency_failures_total{dependency="redis"}[5m]))

# Estimated redirect p95 from histogram buckets, in seconds.
histogram_quantile(0.95,
  sum by (le) (rate(smallchop_http_request_duration_seconds_bucket{route="/r/{code}"}[5m])))
```

### HTTP server-error ratio

The fraction of application-route requests answered with 5xx:

```promql
(
  sum(rate(smallchop_http_requests_total{route=~"/|/shorten|/r/\\{code\\}",status_class="5xx"}[5m]))
  or vector(0)
)
/ sum(rate(smallchop_http_requests_total{route=~"/|/shorten|/r/\\{code\\}"}[5m]))
```

A counter series exists only after its first request, so healthy traffic has no 5xx series. `or vector(0)` fills that empty numerator. It is deliberately absent from the denominator, so missing telemetry does not read as a zero error rate.

| Situation | Result |
| --- | --- |
| Traffic, no 5xx series | `0` |
| Traffic with errors | 5xx share of the same routes |
| Application restart | `rate` handles the counter reset; see the restart limit below |
| Series present, no requests in the window | `NaN` (undefined) |
| Scrape unavailable | Older samples still answer until they leave the 5-minute window; then empty |
| Target never scraped or not configured | Empty |

Because a failed scrape can leave a healthy-looking ratio for several minutes, check scrape health separately. Substitute your collector's job name:

```promql
# The configured target cannot be scraped.
up{job="smallchop"} == 0

# No such target exists, for example after a discovery or configuration error.
absent(up{job="smallchop"})
```

Limits of these class-based counters as an availability measure:

- `rate` cannot see increments that happened before a series was first scraped. Each `route`/`method`/`status_class` series is created by its first request, so a whole burst of 5xx on a previously error-free route and method can land before the next scrape and read as `0`.
- After a restart, the window can still hold samples from the previous process. A lower new value is then treated as a counter reset and counted from zero, but an equal or higher one is indistinguishable from the old series, so only the difference is counted.
- Only requests the app completes are counted. Caddy 502s while the app is down, TLS or network failures, and requests lost when the process exits are invisible.
- `5xx` does not separate 500 from 503, and a caller that gave up can still be recorded as 503.
- `4xx`, including 429 rate limiting, stays in the denominator and is not counted as an error.
- A successful Mongo fallback after a Redis failure is a success here; see the dependency counters.

The [promtool cases](scripts/testdata/error-ratio.test.yml) cover each row above:

```sh
promtool test rules scripts/testdata/error-ratio.test.yml
```

They evaluate synthetic series; they are not evidence from a running collector.

### Histogram estimates

Finite bucket bounds, in seconds: `0.00025`, `0.0005`, `0.001`, `0.0025`, `0.005`, `0.01`, `0.025`, `0.05`, `0.1`, `0.25`, `0.5`, `1`, `2`, `5`, `15`, `60`, plus `+Inf`.

`histogram_quantile` interpolates inside the bucket that holds the quantile, so the error can be as large as that bucket's width: 0.25 ms below 0.5 ms, 0.5 ms from 0.5 to 1 ms and 1.5 ms from 1 to 2.5 ms. With the previous first bound of 5 ms, a route whose requests all finished faster than that reported a p95 of 4.75 ms however fast it was.

The four sub-5 ms bounds follow the range already seen by clients: [redirect qualification](benchmarks/qualification.md) recorded median p95 values of 0.31 ms (direct, 5,000 requests/s) to 1.78 ms (one-CPU Caddy) with warm Redis. Those runs predate this instrumentation, so they guide bucket placement and say nothing about this version's latency. The slower bounds, including those near the dependency budgets, are unchanged.

**Series cost:** each observed `route`/`method`/`status_class` combination exports 19 histogram series (16 finite buckets, `+Inf`, `_sum`, `_count`), up from 15. A process that has served 11 combinations goes from 165 to 209. The labels allow at most 6 routes × 10 methods × 5 status classes, so the extra cost cannot exceed 1,200 series per process. Buckets are shared by every route.

**Comparing with k6:** the two measure different things. The histogram times the app's handler, from routing through rate limiting, dependency calls and response writing. It excludes network transit, Caddy, TLS, the server's reading of request headers, the final flush to the client and completion-log emission. k6 `http_req_duration` covers sending, waiting and receiving as seen by the client, so expect it to be higher, and do not subtract one p95 from the other. To compare one run, scrape the bucket counters immediately before and after the measured phase, apply `histogram_quantile` to the increase, and report it beside k6's p95 with these boundaries stated.

## Request logs

The app emits JSON logs to stdout. Every application request receives a server-generated `X-Request-ID`; caller-provided IDs are replaced. Completion logs contain that ID, fixed route, bounded method, final status and duration. Dependency warnings share the ID and identify only the dependency and operation. Destinations, raw paths/queries, request bodies, client addresses and raw driver errors are omitted. Request IDs support local correlation; this is not distributed tracing.

A request can return 308 while emitting Redis failure warnings because Mongo fallback succeeded. Check both HTTP outcomes and dependency counters. A 404 is an absent mapping, while unavailable required storage returns a bounded 503. For a returned request ID, filter the app JSON logs to follow its completion and dependency warnings.

## Reproducible failure and recovery check

From the repository root, with Docker Compose 2.24.4+:

```sh
python3 scripts/check-dependencies.py > /tmp/smallchop-dependency-check.json
```

The check uses example disposable credentials in temporary files, a free loopback port and fresh project-scoped storage. It refuses existing resources for `smallchop-local-dependency-check`, locks against overlapping local runs, and removes only the resources it creates. It uses subnet `172.30.82.0/29`; adjust the script's dedicated subnet if it conflicts with your environment. Real root `.env` files are not read.

One app process stays up through both outages and both recoveries. Its container ID, PID and start time are recorded once the Redis client is warmed, before anything is disrupted, and compared after each phase.

| Phase | App process | What it establishes |
| --- | --- | --- |
| `baseline` | Original | Live/ready, cold miss/fill, warm hit, exact `Location` and native Redis value |
| `redis_outage` | Original | Ready stays 200; a mapping created now redirects from MongoDB within 1s, with one get and one set failure |
| `redis_recovery` | Original | That mapping misses, fills Redis with the exact destination, then hits |
| `mongo_outage` | Original | Live 200, ready 503, cached redirect 308; cold redirect and creation return 503 with matching failure counters |
| `mongo_recovery` | Original | Ready returns within 15s of MongoDB being healthy; a cold lookup and a creation succeed |
| `redis_offline_startup` | New, started without Redis | Serves from MongoDB within 1s, then fills and hits once Redis starts |
| `required_mongo_startup` | New, started without MongoDB | Exits non-zero within the startup bound and logs the startup failure |
| `restored_startup` | New | Mappings are read from MongoDB and the legacy access count is unchanged |

Every request must return a server-generated ID whose completion log matches its status and whose dependency warnings match the expected operations exactly. The JSON result groups requests and counter deltas by phase. `app_lifetime` marks which process they belong to; counters and logs are not compared across lifetimes. Other requests have a 3.5s budget. A failed run keeps the completed phases and marks the failing one. Before cleanup it records the app process state, current counters and allowlisted app log fields under `diagnostics`, and a redacted, bounded tail of a failed Docker command's stderr under `stderr_tail`.

## Production routing check

The local stack forwards `/readyz`, so it cannot show what the production Caddyfile exposes. With Docker Compose 2.24.4+:

```sh
python3 scripts/check-production-routing.py > /tmp/smallchop-routing-check.json
```

It runs `deploy/docker-compose.yml` with the unmodified `deploy/caddy/Caddyfile`, disposable example credentials and the test host `smallchop.test`. Setting `EMAIL=internal` turns `tls {$EMAIL}` into Caddy's internal CA, so no public certificate is requested; the check trusts only that generated root. Test-only overrides bind Caddy's port 443 to a free loopback port and wait for MongoDB before starting the app. No DNS or hosts-file change is needed.

It proves that `/livez`, the form, creation and redirects work through Caddy; `/readyz` returns 404 from Caddy without reaching the app; `/metrics` returns 404; readiness and metrics are served on the backend network; scrapes leave application request counters unchanged; and Compose publishes neither app port. It uses subnet `172.30.84.0/29`, refuses existing resources for `smallchop-local-routing-check` and removes only what it creates. It tests HTTPS only: port 80, including any HTTP-to-HTTPS redirect, is not exercised. It does not test DNS, public certificates, firewalls or a live host.

A failed run records the same `stderr_tail` as the recovery check and, under `diagnostics`, allowlisted app log fields and a redacted tail of the Caddy log.

## Continuous integration

[Go CI](.github/workflows/go-ci.yml) owns formatting, lint, vet, race tests and the script unit tests on every pull request and push to `main`. [Operational CI](.github/workflows/operations.yml) runs the recovery and production routing checks when application, deployment or script files change. Benchmark CI validates both cache modes separately. Performance comparisons should use the final reviewed revision: instrumentation changes per-request work, so earlier measurements are not directly attributable to this version.
