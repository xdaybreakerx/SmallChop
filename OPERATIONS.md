# Operating SmallChop

The app has two HTTP listeners. Caddy forwards application traffic to port 8080, which never serves `/metrics` (application `/metrics` returns 404). Metrics are served on a separate listener configured with `METRICS_LISTEN_ADDR`.

`METRICS_LISTEN_ADDR` has **no application authentication** and no TLS. Do not publish the metrics port by default.

- **Standalone binary default:** `127.0.0.1:9090` (IPv4 loopback only).
- **Compose default:** `deploy/docker-compose.yml` and `deploy/compose.local.yml` set `METRICS_LISTEN_ADDR` to `${METRICS_LISTEN_ADDR:-:9090}` without publishing any app port, and Caddy does not route to it. A collector on the Compose backend network can scrape `http://app:9090/metrics`.
- **Loopback deployments:** leave `METRICS_LISTEN_ADDR` unset (`127.0.0.1:9090`) or set `[::1]:9090` for a local collector or tunnel.
- **Private-interface deployments:** set an explicit private interface IP and port, such as `10.0.0.5:9090` or `[fd00::5]:9090`, and restrict access with host or network firewall rules.
- **All-interface binds:** `:9090`, `0.0.0.0:9090` or `[::]:9090` should only be used inside an unpublished container network or behind strict firewall rules.

Valid values use `host:port` or `:port` with an empty host or IP literal (no hostnames, URLs, paths or IPv6 zone IDs) and a port from `1` to `65535` other than application port `8080`. Invalid values or an already-occupied port cause the app to exit at startup.

## Health and dependency contract

| Endpoint | Meaning | Dependency work |
| --- | --- | --- |
| `GET /livez` | 200 while the process can serve HTTP | None |
| `GET /readyz` | 200 when required MongoDB is reachable; otherwise 503 | One Mongo ping bounded by the smaller of `MONGO_TIMEOUT`/`REQUEST_TIMEOUT` and the caller's context |
| `GET /metrics` (on `METRICS_LISTEN_ADDR`) | Prometheus text exposition; no authentication | None |

Health endpoints also accept HEAD and return `Cache-Control: no-store`. Other methods return 405.

MongoDB is required at startup, for creating links and for uncached redirects. Redis is optional, so its failure does not affect readiness. Cached redirects can still succeed while `/readyz` returns 503.

Local Compose checks the app's liveness only, so a healthy app container does not mean MongoDB is reachable. Don't restart a live app just because a dependency is down.

The production Caddyfile returns 404 for `/readyz` because each request pings MongoDB and is not rate limited. Probe `http://app:8080/readyz` from the backend network instead. `/livez` stays public, and local Caddy forwards both.

If the app cannot reach MongoDB at startup, it logs a `reason` and exits. The reason is `authentication`, `dns`, `connection`, `timeout`, `invalid_configuration` or `unknown`. Raw driver errors are left out because they can contain the connection string.

### The `longURL` index

The app looks up each submitted URL before saving it. At startup it creates an index for that lookup if none exists, using whatever remains of `STARTUP_TIMEOUT` after connecting. It starts serving HTTP once that finishes.

If this fails, the app logs `longURL index not confirmed; creating links may be slow` with a `reason`, then serves without the index. Redirects still work, but creating links gets slower as the collection grows and can return 503. The [index study](benchmarks/dione/longurl-index/README.md) has measurements.

- **`timeout`:** MongoDB aborts the unfinished build, so restarting with the same limit may fail again. Raise `STARTUP_TIMEOUT` (up to `1m`) and recreate the app, or build the index by hand.
- **Any other reason:** check for an existing index named `longURL_1` with different options, and that the app's MongoDB user can create indexes.

To build it by hand, add your usual Compose arguments to this command. It is safe to repeat:

```sh
docker compose ... exec -T mongo sh -c 'mongosh --quiet --username "$MONGO_APP_USERNAME" --password "$MONGO_APP_PASSWORD" --authenticationDatabase "$MONGO_DB_NAME" "$MONGO_DB_NAME" --eval "db.urls.createIndex({longURL: 1})"'
```

It prints `longURL_1` when the index is ready.

With the local stack running:

```sh
curl -i http://127.0.0.1:8080/livez
curl -i http://127.0.0.1:8080/readyz
scripts/local.sh metrics
scripts/local.sh logs
```

Replace 8080 if you changed `LOCAL_HTTP_PORT`. The metrics command reads the endpoint from inside the app container.

## Metric semantics

| Metric | Labels | Meaning |
| --- | --- | --- |
| `smallchop_http_requests_total` | `route`, `method`, `status_class` | Completed application requests, including limiter rejections and health checks |
| `smallchop_http_request_duration_seconds` | Same | Histogram covering application handler/limiter/dependency time and completion-log emission; excludes network transit |
| `smallchop_rate_limited_requests_total` | `route`: `/shorten` or `/r/{code}` | Requests rejected with 429 by the per-client limiter; they also remain in the `4xx` class of `smallchop_http_requests_total` |
| `smallchop_cache_reads_total` | `outcome`: hit/miss/error | Actual cache lookups; an empty cache miss is not a dependency error |
| `smallchop_cache_fills_total` | `outcome`: success/error | Fill attempts after successful authoritative reads |
| `smallchop_dependency_failures_total` | `dependency`, `operation` | Failed app operations: Redis get/set, Mongo find/save/ping; absent mappings are excluded |

When reading these counters:

- They count app operations, not driver retries, database commands or visits to a link. One Mongo save may involve several driver commands.
- A failed cache get followed by a failed fill counts as two failures.
- A cancelled request can also fail a dependency operation, so a failure count alone does not prove an outage.
- With the cache disabled, there are no cache reads or fills.
- All metrics reset when the app restarts. Use rates or increases instead of comparing raw values across restarts.
- Scrapes are not counted as application requests.

Route labels are `/r/{code}`, `/shorten`, `/`, `/livez`, `/readyz` or `unmatched`. Unknown methods become `other`, and statuses are grouped into classes such as `3xx`. Labels never contain URLs, short codes, IPs, request IDs or error text.

Example Prometheus queries:

```promql
# Redirect cache hit fraction; undefined when no cache reads occur.
sum(rate(smallchop_cache_reads_total{outcome="hit"}[5m]))
/ sum(rate(smallchop_cache_reads_total[5m]))

# Rate-limit rejections; exact, unlike the sampled 429 log events.
sum by (route) (rate(smallchop_rate_limited_requests_total[5m]))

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

A counter series exists only after its first request, so an app with no errors has no 5xx series. `or vector(0)` fills that gap in the numerator. The denominator has no such fallback, so missing data does not look like a zero error rate.

| Situation | Result |
| --- | --- |
| Traffic, no 5xx series | `0` |
| Traffic with errors | 5xx share of the same routes |
| Application restart | `rate` handles the counter reset; see the restart limit below |
| Series present, no requests in the window | `NaN` (undefined) |
| Scrape unavailable | Older samples still answer until they leave the 5-minute window; then empty |
| Target never scraped or not configured | Empty |

After scrapes start failing, the ratio can look healthy for several minutes. Check scrape health separately, using your collector's job name:

```promql
# The configured target cannot be scraped.
up{job="smallchop"} == 0

# No such target exists, for example after a discovery or configuration error.
absent(up{job="smallchop"})
```

These counters have limits as a measure of availability:

- `rate` cannot see increments that happened before a series was first scraped. If a route and method had no earlier errors, a whole burst of 5xx can land before the next scrape and read as `0`.
- After a restart, the window can still hold samples from the old process. If the new value is lower, Prometheus sees a reset and counts from zero. If it is equal or higher, Prometheus counts only the difference.
- Only requests the app completes are counted. Caddy 502s while the app is down, TLS or network failures, and requests lost when the process exits do not appear.
- `5xx` does not separate 500 from 503. A request whose caller gave up can still be recorded as 503.
- `4xx`, including 429 rate limiting, counts as traffic but not as an error. Use `smallchop_rate_limited_requests_total` to watch rate limiting.
- A redirect that falls back to MongoDB after a Redis failure counts as a success. The dependency counters show the failure.

The [promtool cases](scripts/testdata/error-ratio.test.yml) cover each row above:

```sh
promtool test rules scripts/testdata/error-ratio.test.yml
```

These tests use synthetic series, not data from a running collector.

### Histogram estimates

Finite bucket bounds, in seconds: `0.00025`, `0.0005`, `0.001`, `0.0025`, `0.005`, `0.01`, `0.025`, `0.05`, `0.1`, `0.25`, `0.5`, `1`, `2`, `5`, `15`, `60`, plus `+Inf`.

`histogram_quantile` estimates a position inside the bucket that holds the quantile. The error can be as large as that bucket's width: 0.25 ms below 0.5 ms, 0.5 ms from 0.5 to 1 ms and 1.5 ms from 1 to 2.5 ms.

The four bounds below 5 ms cover the range clients saw in the [redirect qualification](benchmarks/qualification.md). With warm Redis at 5,000 requests/s, median p95 ran from 0.31 ms (direct) to 1.78 ms (one-CPU Caddy). Those runs predate the metrics, so they explain the bucket choice, not the current latency. An earlier version started at 5 ms and reported a p95 of 4.75 ms for any route that was always faster than that.

**Series cost:** each observed `route`/`method`/`status_class` combination exports 19 histogram series: 16 finite buckets, `+Inf`, `_sum` and `_count`. A process that has served 11 combinations exports 209. The four added bounds account for 4 series per combination, or at most 1,200 per process across 6 routes, 10 methods and 5 status classes. Every route uses the same buckets.

**Comparing with k6:** the two measure different things, so don't subtract one p95 from the other.

- The histogram covers routing, rate limiting, dependency calls, writing the response and writing any completion log. It excludes the network, Caddy, TLS, reading request headers and the final flush to the client.
- k6 `http_req_duration` covers sending, waiting and receiving as the client sees them. Expect it to be higher.

To compare one run, scrape the bucket counters immediately before and after the measured phase and apply `histogram_quantile` to the increase. Report it beside k6's p95 and state what each one covers.

### Local Prometheus and Grafana profile

`deploy/compose.local.yml` includes an opt-in `monitoring` profile for inspecting live metrics locally without changing the default stack, CI or disposable verification scripts:

```sh
COMPOSE_PROFILES=monitoring scripts/local.sh up
```

Pass `COMPOSE_PROFILES=monitoring` with subsequent `scripts/local.sh` commands (`status`, `logs`, `stop`, `down`, `reset --delete-local-data`) so Compose includes the profiled containers, or invoke `docker compose` directly with `--profile monitoring`.

- **Prometheus** (`prom/prometheus:v3.13.7`) joins only the backend Compose network, scrapes `http://app:9090/metrics` (`job="smallchop"`) every 15 seconds, keeps at most 24 hours / 256 MB of local TSDB data in the `prometheus-data` volume and publishes no host port. If you override the app's metrics bind address away from `:9090` on the internal network, update [deploy/monitoring/prometheus.yml](deploy/monitoring/prometheus.yml) to match.
- **Grafana** (`grafana/grafana-oss:13.4.1`) binds to loopback only at `http://127.0.0.1:3000` (configurable via `LOCAL_GRAFANA_PORT` in `.env.local`), enables read-only anonymous viewing with login and sign-up disabled, and pre-provisions the Prometheus datasource and `SmallChop Overview` home dashboard.
- The provisioned dashboard covers scrape health (`up{job="smallchop"}`), the `promtool`-tested HTTP 5xx server-error ratio, HTTP request rate by route and status class, redirect cache hit ratio, redirect latency p95/p99, rate-limited requests (429) and dependency failures by dependency and operation.

## Request logs

The app writes JSON logs to stdout. Every application request gets a server-generated `X-Request-ID`, which replaces any ID sent by the caller. Every completed request is counted in the metrics, but **not every request is logged**. A logged request produces one `http request completed` event. The first matching row decides:

| Request | Level | Logged |
| --- | --- | --- |
| Any 5xx | `ERROR` | Always |
| A dependency failure or request warning, including a successful fallback such as a 308 | `WARN` | Always |
| Successful `/livez` or `/readyz` | | Never |
| 429 | `WARN` | 1% sample |
| Any other 2xx, 3xx or 4xx, including 404 | `INFO` | 1% sample |

The 1% rate is fixed. A request is sampled when the first 16 hex digits of its ID, read as an unsigned integer, are divisible by 100. Most successful requests therefore have an ID but no log line, and the missing line cannot be recovered. Use the HTTP counters for traffic by status class and the rate-limit counter for 429s. No counter isolates 404s.

The event contains `request_id`, `route`, `method`, `status` and `handler_duration_seconds`. Route and method use the same fixed values as the metric labels. Two more fields appear only when they have content:

- `dependency_failures` lists each failed operation once, such as `["redis get","redis set"]`.
- `warnings` lists up to eight fixed messages.

The event never includes destinations, raw paths or queries, request bodies, client addresses or raw driver errors. Startup, shutdown and other lifecycle messages are separate lines and are not sampled.

To investigate one request, search the app logs for its ID. IDs are local to this app and do not provide distributed tracing. Check the dependency counters as well as the HTTP status: a request can return 308 after a Redis failure because the MongoDB fallback worked. A 404 means the link does not exist; a 503 means MongoDB was unavailable.

### Duration and unfinished requests

`handler_duration_seconds` is taken before the event is written. `smallchop_http_request_duration_seconds` is observed after it, so the histogram also includes the time that request spent writing its log.

Neither includes unfinished requests:

- **Hung or panicking handler:** there is no request count, histogram sample or completion event, and any collected warnings are lost. Cache and dependency counters it already reached still count.
- **Blocked log write:** the request has been counted, but it is missing from the histogram until the write returns. It stays missing if the process exits first.

Go's `net/http` logs a recovered panic separately. These lines arrive at `INFO`, so don't search only for `ERROR`. They may include a client address, the panic value and a stack trace, so treat them as sensitive.

Monitor latency and timeouts from outside the app as well.

### Log rotation and overload

Both Compose files give the app container `json-file` rotation (three files of 10 MB) with `non-blocking` delivery and a 4 MB buffer. Logging is **best effort**. If output falls behind and the buffer fills, Docker drops lines of any level, including `ERROR` and `WARN`, without reporting how many.

Errors and degraded requests are never sampled, so an outage under traffic can also rotate older lines out quickly. Use the counters as the record of what failed.

Recreate the containers to apply a change to these settings. Other services use the Docker daemon's defaults.

## Reproducible failure and recovery check

From the repository root, with Docker Compose 2.24.4+:

```sh
python3 scripts/check-dependencies.py > /tmp/smallchop-dependency-check.json
```

The check creates a fresh `smallchop-local-dependency-check` project with temporary example credentials, its own storage and a free loopback port. It never reads your root `.env` files. It refuses to reuse existing resources, prevents overlapping local runs and removes only what it creates. It uses subnet `172.30.82.0/29`; change it in the script if it conflicts with your network.

One app process stays up through both outages and both recoveries. The check records its container ID, PID and start time before the first outage and compares them after each phase.

| Phase | App process | What it establishes |
| --- | --- | --- |
| `baseline` | Original | Live/ready, `longURL` index created and used, cold miss/fill, warm hit, exact `Location` and native Redis value |
| `redis_outage` | Original | Ready stays 200; a mapping created now redirects from MongoDB within 1s, with one get and one set failure |
| `redis_recovery` | Original | That mapping misses, fills Redis with the exact destination, then hits |
| `mongo_outage` | Original | Live 200, ready 503, cached redirect 308; cold redirect and creation return 503 with matching failure counters |
| `mongo_recovery` | Original | Ready returns within 15s of MongoDB being healthy; a cold lookup and a creation succeed |
| `redis_offline_startup` | New, started without Redis | Serves from MongoDB within 1s, then fills and hits once Redis starts; the existing index is unchanged |
| `required_mongo_startup` | New, started without MongoDB | Exits non-zero within the startup bound and logs the startup failure |
| `restored_startup` | New, started without the `longURL` index | The index is created, mappings are read from MongoDB and the legacy access count is unchanged |
| `index_failure_startup` | New, started with a conflicting index | Logs one warning, then still creates links and redirects |

Every request must return a server-generated ID, and its logs must follow the [logging policy](#request-logs):

- 5xx and degraded requests have exactly one event with the right status, level and failed operations.
- Successful health checks have none.
- Other requests have one only when their ID falls in the 1% sample.

Requests have a 3.5s budget unless the table gives a shorter one.

The JSON result groups requests and counter changes by phase. `app_lifetime` shows which app process they belong to; counters and logs are never compared across processes. `correlated_logs` counts the matched events.

A failed run keeps the completed phases and marks the one that failed. `diagnostics` holds the app's process state, counters and selected log fields from before cleanup. `stderr_tail` holds the redacted last lines of a failed Docker command.

## Production routing check

The local stack forwards `/readyz`, so it cannot show what the production Caddyfile exposes. With Docker Compose 2.24.4+:

```sh
python3 scripts/check-production-routing.py > /tmp/smallchop-routing-check.json
```

It runs `deploy/docker-compose.yml` with the unmodified `deploy/caddy/Caddyfile`, temporary example credentials and the test host `smallchop.test`. No DNS or hosts-file change is needed. `EMAIL=internal` makes Caddy use its internal CA, so no public certificate is requested. The check trusts only that CA.

The test overrides three things: it uses MongoDB 9.0.9, because 9.0.2 rejects the Ubuntu kernel on GitHub's runners; it binds Caddy's port 443 to a free loopback port; and it adds `build: .` to build the checked-out app under a synthetic local `APP_IMAGE`. It uses `deploy/docker-compose.yml`'s own healthchecks and dependency gating.

It checks that:

- `/livez`, the form, link creation and redirects work through Caddy.
- `/readyz` returns 404 from Caddy without reaching the app, and `/metrics` returns 404.
- Readiness and metrics are available on the backend network.
- Scrapes leave the application request counters unchanged.
- Compose publishes neither app port.

It does not test port 80 (including any redirect to HTTPS), DNS, public certificates, firewalls or a live host.

The check uses subnet `172.30.84.0/29`, refuses to reuse existing `smallchop-local-routing-check` resources and removes only what it creates. A failed run records `stderr_tail` as above. Its `diagnostics` hold selected app log fields and the redacted end of the Caddy log.

## Continuous integration

- [Go CI](.github/workflows/go-ci.yml) runs on every pull request to `main` and push to `main`. It checks formatting, the local Compose configuration, lint and vet, then runs race tests, script unit tests, short fuzz tests and the promtool cases.
- [Operational CI](.github/workflows/operations.yml) runs the recovery and routing checks when application, dependency, deployment or script files change.
- [Benchmark CI](.github/workflows/benchmarks.yml) checks the load-test harness and both cache modes. It does not enforce performance thresholds.

Logging and metrics add work to every request, so benchmarks from before they were added do not describe this version. Measure the final reviewed revision when comparing performance. The [Dione study](benchmarks/dione/README.md) shows the measured cost.
