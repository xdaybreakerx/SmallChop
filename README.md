# SmallChop

SmallChop is a URL shortener written in Go. It stores links in MongoDB, caches redirects in Redis and runs behind Caddy. Docker Compose starts the whole stack locally.

The [Dione study](benchmarks/dione/README.md) measures how much request logging and metrics slow it down. The [results](#benchmarks) are summarized below.

## Quick start

You need Git and Docker with Compose v2.20 or later. The smoke check also needs Python 3.

```sh
git clone https://github.com/xdaybreakerx/SmallChop
cd SmallChop
cp deploy/env/local.env.example .env.local
scripts/local.sh up
scripts/local.sh smoke
```

Open http://127.0.0.1:8080. If that port is taken, change `LOCAL_HTTP_PORT` in `.env.local` and run `scripts/local.sh up` again.

`scripts/local.sh down` removes the containers and keeps your links. See [CONTRIBUTING.md](CONTRIBUTING.md#running-locally) for the other commands, configuration and troubleshooting.

The page loads HTMX and Tailwind from jsDelivr, so your browser needs access to that CDN for styling and inline results.

## How it works

1. `POST /shorten` validates an HTTP(S) URL, reuses an existing mapping or saves a new one in MongoDB, then returns a short link. The app encodes the numeric ID in base 52.
2. `GET /r/{code}` checks Redis first. A hit returns a 308 redirect without touching MongoDB.
3. On a miss, the Go app reads MongoDB, tries to cache the destination for one hour and redirects.

| Failure | Result |
| --- | --- |
| Redis is down | Redirects fall back to MongoDB |
| MongoDB is down | Cached redirects still work. New links and uncached redirects return 503 |
| MongoDB is unreachable at startup | The app exits |
| The code has no link | 404 |
| A client exceeds its rate limit | 429 |

[Request behavior and configuration](CONTRIBUTING.md#request-behavior-and-configuration) lists the exact limits, timeouts and status codes.

## Metrics

Prometheus metrics have their own listener with no application authentication. Outside Compose, `METRICS_LISTEN_ADDR` defaults to `127.0.0.1:9090` (loopback only). Compose sets it to `:9090` on the unpublished internal network so collectors can scrape `http://app:9090/metrics`, and `scripts/local.sh metrics` prints the current values.

For non-Compose deployments, keep the loopback default or bind a specific private interface (for example `10.0.0.5:9090` or `[::1]:9090`) and do not publish the port publicly. The [operations guide](OPERATIONS.md) covers `METRICS_LISTEN_ADDR`, health checks, metrics and logs.

## Benchmarks

The [Dione study](benchmarks/dione/README.md) compared the app with and without request logging and metrics. The first version logged every request and raised median p95 latency at 11,000 requests/s from 0.84 ms to 9.14 ms. The revised version logs a 1% sample of routine requests, plus every server error and dependency failure.

In the [final comparison](benchmarks/dione/final/REPORT.md), all 24 runs completed without HTTP errors or dropped iterations. Tail latency still exceeded the regression thresholds at 5,000 and 11,000 requests/s.

| Requests/s | p95 before → after | p99 before → after | Over the limit |
| ---: | ---: | ---: | --- |
| 1,000 | 0.304 → 0.306 ms | 0.360 → 0.374 ms | None |
| 5,000 | 0.310 → 0.317 ms | 0.804 → 1.153 ms | p99 |
| 8,000 | 0.367 → 0.420 ms | 3.97 → 4.19 ms | None |
| 11,000 | 1.08 → 3.91 ms | 5.99 → 11.57 ms | p95 and p99 |

"Before" is the version without this instrumentation. Each figure is the median of three 30-second runs with a warm Redis cache. The load generator shared one VM with the services and called the Go app directly, bypassing Caddy. The results describe this setup only.

Docker buffers log output to limit how long requests wait on a slow receiver. When the buffer fills, Docker drops messages, including warnings. In two tests with Redis down and a simulated stalled log receiver, all 60,002 redirects succeeded and about 48% of warnings were lost.

A [separate study](benchmarks/dione/longurl-index/README.md) covers creating links. The duplicate-URL lookup had no index, so at 1,000,000 links, 97% of requests at 10 creates/s returned 503. With the index, none did, and one client's median fell from 130 ms to 0.47 ms.

The [benchmark guide](benchmarks/README.md) explains how to run the load tests yourself.

## Tests

```sh
go test -race ./...
python3 -m unittest discover -s scripts -p 'test_*.py'
```

[CI](.github/workflows/go-ci.yml) runs these with linting and short fuzz tests. `python3 scripts/check-dependencies.py` stops and restarts Redis and MongoDB in a disposable stack to test recovery. It needs Compose v2.24.4 or later. The [development checks](CONTRIBUTING.md#development-checks-and-dependency-baseline) list the tool versions.

## Deployment

Local Compose is the supported way to run SmallChop. The manual [deployment workflow](.github/workflows/go-cd.yml) replaces `.env` from `PRODUCTION_ENV` alone ([#25](https://github.com/xdaybreakerx/SmallChop/issues/25)), configures restart policies and health gating for the app, Redis and MongoDB ([#26](https://github.com/xdaybreakerx/SmallChop/issues/26)), deploys the built commit's immutable image digest and requires `PUBLIC_BASE_URL` ([#31](https://github.com/xdaybreakerx/SmallChop/issues/31)).

Verify the stored `PRODUCTION_ENV` secret against `deploy/env/production.env.example` (including `PUBLIC_BASE_URL`) before running a manual deploy. [Deployment configuration](CONTRIBUTING.md#deployment-configuration) lists the remaining prerequisites.

## Credits

- [Annis Souames's tutorial](https://getstream.io/blog/url-shortener/) informed the original Go, HTMX and Redis implementation.
- [This Stack Overflow discussion](https://stackoverflow.com/questions/742013/how-do-i-create-a-url-shortener) informed the short-code algorithm.
- [Tyler Langlois's Caddy vs. Nginx comparison](https://blog.tjll.net/reverse-proxy-hot-dog-eating-contest-caddy-vs-nginx/) inspired the choice of Caddy and the performance testing.

Contributions are welcome through [pull requests](CONTRIBUTING.md#submit-a-pull-request). SmallChop is available under the [MIT License](LICENSE).
