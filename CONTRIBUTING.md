# Contributing to SmallChop

Start with the [README](README.md) for an overview of the app. This guide covers local setup, request rules, tests and deployment configuration.

## Running Locally

You need Git and Docker with Compose v2.20 or later. The smoke check also needs Python 3.

```sh
git clone https://github.com/xdaybreakerx/SmallChop
cd SmallChop
cp deploy/env/local.env.example .env.local
scripts/local.sh up
scripts/local.sh smoke
```

Open http://127.0.0.1:8080. If that port is taken, change `LOCAL_HTTP_PORT` in `.env.local`.

Caddy serves HTTP on loopback. The app, Redis and MongoDB publish no ports. The credentials in the example file are for local development only; production credentials belong in `.env`.

| Command | What it does |
| --- | --- |
| `scripts/local.sh up` | Builds the app, starts the stack and waits for every service to be healthy |
| `scripts/local.sh smoke` | Checks the form, link creation, and exact cold and warm redirects through Caddy |
| `scripts/local.sh status` | Lists the containers |
| `scripts/local.sh logs` | Prints the last 100 log lines from each service |
| `scripts/local.sh metrics` | Prints the current Prometheus metrics |
| `scripts/local.sh stop` | Stops the containers and keeps them and the MongoDB data |
| `scripts/local.sh down` | Removes the containers and network; keeps the MongoDB data |
| `scripts/local.sh reset --delete-local-data` | Removes the containers, network and MongoDB data |

The app needs MongoDB at startup but can start without Redis. `up` waits for all services, so it still reports an unhealthy Redis.

The smoke check does not test browser JavaScript, cache use or performance.

### Changing credentials or running several stacks

MongoDB creates its users and database only when its storage is empty. If you change the credentials or database name later, reset the local data.

The helper always uses `deploy/compose.local.yml`, `.env.local` and the `smallchop-local` project. It ignores any `docker-compose.override.yml`. To run a separate stack:

1. Prefix every command with a project name, such as `LOCAL_PROJECT=smallchop-local-my-test`. The name must start with `smallchop-local-`.
2. Set a free `LOCAL_HTTP_PORT` in `.env.local`.
3. If both stacks run at once, also set an unused `LOCAL_PROXY_SUBNET`, with `LOCAL_PROXY_IP` and `LOCAL_APP_PROXY_IP` inside it.

`reset` only accepts these local project names, so it cannot delete the production volumes. Don't use it to migrate production storage. See [Docker's project-name rules](https://docs.docker.com/compose/how-tos/project-name/) for how Compose separates projects.

### Optional local Prometheus and Grafana

The default local stack starts only Caddy, the app, Redis and MongoDB. To also start Prometheus and Grafana with a pre-provisioned SmallChop dashboard, opt in to the `monitoring` Compose profile:

```sh
COMPOSE_PROFILES=monitoring scripts/local.sh up
```

Open http://127.0.0.1:3000 (read-only anonymous viewer, bound to loopback only). If port 3000 is taken, change `LOCAL_GRAFANA_PORT` in `.env.local`. Prometheus stays unpublished on the backend Compose network and scrapes `http://app:9090/metrics` with 24h / 256 MB retention.

Pass `COMPOSE_PROFILES=monitoring` to `status`, `logs`, `stop`, `down` and `reset --delete-local-data` so those commands include Prometheus and Grafana. Default `scripts/local.sh up`, CI and disposable verification scripts remain unaffected. See [OPERATIONS.md](OPERATIONS.md#local-prometheus-and-grafana-profile) for details of the provisioned dashboard panels.

### Request behavior and configuration

**Creating links**

- `POST /shorten` accepts one `url` field in an `application/x-www-form-urlencoded` body.
- The URL must be absolute, use HTTP or HTTPS, include a hostname and contain no username or password. The limit is 2,048 bytes for the URL and 16 KiB for the whole form body.
- The app keeps path escaping, query encoding and order, and fragments as submitted. Fragments dropped by older versions cannot be recovered.
- Localhost and private addresses are allowed because the app never fetches a destination. It does not check a destination's reputation.

**Following links**

- `GET /r/{code}` returns a 308 redirect. Codes encode positive signed 64-bit IDs, and each ID has one valid code. For example, `bc` is rejected as an alias of `c`.
- A cache hit makes no MongoDB call. Any other redirect makes at most one MongoDB lookup.
- If a cache read fails, the app falls back to MongoDB. If a cache fill fails, the redirect still succeeds.
- Redirects do not count visits. Older records may keep an `accessCount` value, but the app no longer updates it or adds it to new records.

**Error responses**

| Status | Cause |
| --- | --- |
| 400 | Invalid form, URL or short code, or a missing or malformed client address from a trusted proxy |
| 404 | The code has no link, or the path does not exist |
| 405 | Unsupported method |
| 413 | Form body over 16 KiB |
| 429 | Rate limit exceeded |
| 500 | Unexpected internal error |
| 503 | MongoDB is needed but unavailable |

**Public address**

The app requires `PUBLIC_BASE_URL` at startup and uses it to build short links. It must be an HTTP(S) origin without credentials, a path, a query or a fragment. Request headers never affect generated links. Local Compose sets the value from `LOCAL_HTTP_PORT`. The production example uses the placeholder `https://short.example`, which you must replace.

**Rate limits**

Creation and redirects have separate limits for each client IP:

| Route | Requests/s | Burst | Settings |
| --- | ---: | ---: | --- |
| `/shorten` | 2 | 4 | `CREATE_RATE_PER_SECOND`, `CREATE_RATE_BURST` |
| `/r/{code}` | 10 | 20 | `REDIRECT_RATE_PER_SECOND`, `REDIRECT_RATE_BURST` |

Each app instance keeps its own limits. Clients behind the same NAT share one. The defaults are a policy choice, not a measure of capacity.

**Proxy trust**

Caddy is the only public entry point. It replaces `X-Forwarded-For` with the address of its immediate client. The app accepts that header only from the exact IPs in `TRUSTED_PROXY_IPS`, and it must hold a single address. Everyone else is identified by their connection IP.

Compose sets `TRUSTED_PROXY_IPS` to Caddy's fixed address. Outside Compose, leave it empty for direct access or list exact proxy IPs. Ranges are rejected. Adding a CDN or second proxy requires a change to this policy.

Caddy and the app share a dedicated proxy network. Redis and MongoDB stay on the backend network. If a subnet overlaps another Docker or VPN network, change the subnet and both addresses together:

| Setting | Production | Local (`LOCAL_` prefix) |
| --- | --- | --- |
| `PROXY_SUBNET` | `172.30.81.0/29` | `172.30.80.0/29` |
| `PROXY_IP` (Caddy) | `172.30.81.2` | `172.30.80.2` |
| `APP_PROXY_IP` | `172.30.81.3` | `172.30.80.3` |

See the Docker docs on [static IPs](https://docs.docker.com/reference/compose-file/services/#ipv4_address) and the Caddy docs on [upstream headers](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy#headers).

**Cache**

`CACHE_ENABLED` defaults to `true`. Set it to `false` to run without Redis: the app skips all cache connections, reads and fills and otherwise behaves the same. Only `true` and `false` are accepted. Stopping Redis is a different test because it exercises the failure fallback.

**Metrics listener**

`METRICS_LISTEN_ADDR` sets the bind address for Prometheus `/metrics` scraping. It accepts `host:port` or `:port` with an empty host or exact IP address (no hostnames or zone IDs) and a port from `1` to `65535` other than `8080`. Outside Compose, it defaults to `127.0.0.1:9090`. Both Compose files set `${METRICS_LISTEN_ADDR:-:9090}` on the unpublished internal network so backend collectors can scrape `http://app:9090/metrics`. The metrics listener has no application authentication and must not be published publicly; see [OPERATIONS.md](OPERATIONS.md) for loopback and private-interface guidance.

### Dependency budgets and failure checks

| Setting | Default | What it limits |
| --- | --- | --- |
| `REQUEST_TIMEOUT` | `3s` | All Redis and MongoDB work for one request |
| `MONGO_TIMEOUT` | `2s` | One MongoDB lookup, or the whole creation sequence |
| `CACHE_TIMEOUT` | `150ms` | Each cache read or fill, and the Redis check at startup |
| `STARTUP_TIMEOUT` | `10s` | The required MongoDB check and the `longURL` index build at startup |

Values are Go durations above zero and up to `1m`. If the incoming request has an earlier deadline, that deadline applies. These budgets start after the app validates the method and input. Redis commands are not retried, which leaves time for the MongoDB fallback.

The HTTP server has its own limits: 5s to read headers, 10s to read the request, 15s plus `REQUEST_TIMEOUT` to write the response, and 60s for idle connections.

A 503 from `/shorten` does not prove that nothing was saved, because the write may have reached MongoDB before the timeout. Retrying looks for an existing link first. Concurrent requests for the same URL are not guaranteed to share one link.

To test real Redis and MongoDB failures, use Docker Compose **v2.24.4 or later** and Python 3:

```sh
python3 scripts/check-dependencies.py
python3 scripts/check-production-routing.py
```

The first command stops and restarts Redis and MongoDB, then checks redirects, health endpoints, metrics and logs. The second checks which routes the production Caddyfile exposes.

Both use temporary settings and a fresh project, and never read your root `.env` files. They refuse to reuse existing resources and remove only what they create. Their subnets are `172.30.82.0/29` and `172.30.84.0/29`. If one conflicts with your network, change it in the script. Both need Compose v2.24.4 for [attribute replacement](https://docs.docker.com/reference/compose-file/merge/#replace-value).

The operations guide lists each [recovery phase](OPERATIONS.md#reproducible-failure-and-recovery-check), the [routing checks](OPERATIONS.md#production-routing-check) and the [logging policy](OPERATIONS.md#request-logs).

### Troubleshooting

| Problem | Fix |
| --- | --- |
| Port already in use | Change `LOCAL_HTTP_PORT` in `.env.local` and run `scripts/local.sh up` again |
| Docker subnet overlap | Set an unused `LOCAL_PROXY_SUBNET`, with `LOCAL_PROXY_IP` and `LOCAL_APP_PROXY_IP` inside it |
| Settings not loaded | Check that `.env.local` exists and contains the credentials and database name. The helper does not read `.env` |
| MongoDB authentication fails after a credential change | Restore the old credentials, or delete the local data with `scripts/local.sh reset --delete-local-data` |
| Docker permission errors | Check that your user can run Docker and read the repository files mounted into the containers |

## Development checks and dependency baseline

Use Go 1.27.1 and golangci-lint 2.14.0. Run these from the repository root:

```sh
golangci-lint run
go vet ./...
go test -race -coverprofile=/tmp/smallchop-coverage.out ./...
go tool cover -func=/tmp/smallchop-coverage.out
go test ./internal/utils -run '^$' -fuzz '^FuzzEncodeDecode$' -fuzztime=5s
go test ./internal/utils -run '^$' -fuzz '^FuzzDecode$' -fuzztime=5s
python3 -m unittest discover -s scripts -p 'test_*.py'
```

CI reads the Go version from `go.mod`. The Docker build uses the same release and does not update locked modules.

The [benchmark guide](benchmarks/README.md) covers load tests, including a one-command comparison of MongoDB alone and MongoDB with a warm Redis cache.

Current dependency versions:

| Area | Versions |
| --- | --- |
| Go modules | go-redis v9.22.0, MongoDB driver v2.9.1, Prometheus client v1.25.0, miniredis v2.39.0, `x/time` v0.16.0 |
| Browser | HTMX 4.0.0, Tailwind browser 4.3.3 |
| Containers | Redis 8.10.2, Caddy 2.11.6, Alpine 3.24.2 for the app |
| Optional local monitoring | Prometheus 3.13.7, Grafana OSS 13.4.1 |
| MongoDB | 9.0.9 locally, 9.0.2 in production Compose |

GitHub Actions are pinned to release commits.

The page sets HTMX's `noSwap` option for 4xx and 5xx responses, so an error body never replaces the result. Editing the URL or submitting the form clears the old result, and failures show a message in `#error`. Keep this behavior when upgrading HTMX.

Local Compose uses MongoDB 9.0.9 because 9.0.2 rejects the Ubuntu kernel used by CI. Changing the image does not migrate existing data. Follow MongoDB's supported upgrade path between major versions.

## Deployment configuration

Local Compose is the supported way to run SmallChop. The production files are kept for a future deployment:

- `deploy/docker-compose.yml`
- `deploy/caddy/Caddyfile`
- `deploy/env/production.env.example`

Copy the environment examples to the repository root and fill them in there. Git ignores `.env`, `.env.local` and `.env.github-actions`.

To check the production configuration, create `.env` (including `APP_IMAGE` and `PUBLIC_BASE_URL`) and run this from the repository root:

```sh
docker compose --project-directory . --env-file .env -f deploy/docker-compose.yml config --quiet
```

Pass the same arguments to every production Compose command. Plain `docker compose` will not find the file. `--project-directory .` keeps paths and the default project name relative to the repository root. Add any override with another `-f`. See [Docker's Compose path rules](https://docs.docker.com/reference/cli/docker/compose/).

### Before using the deployment workflow

The [deployment workflow](.github/workflows/go-cd.yml) runs only when started manually. Opening or merging a pull request does not deploy anything.

It checks out the built commit, pulls that commit's immutable `@sha256:...` image digest, replaces `.env` atomically (mode `0600`) from `PRODUCTION_ENV` alone via `scripts/write-production-env.sh`, validates `PUBLIC_BASE_URL` and the Compose configuration before updating containers, waits for healthchecks (`up -d --wait`) and confirms the running app matches the pulled image and commit revision. All production services use `restart: unless-stopped`, with MongoDB gated as healthy before the app starts and Redis kept optional.

Resolve or verify these remaining prerequisites before running a manual deploy:

- **Tests:** the workflow does not check that tests passed for the commit it deploys.
- **Production settings:** confirm the stored `PRODUCTION_ENV` GitHub secret matches `deploy/env/production.env.example` and includes a valid `PUBLIC_BASE_URL` (the workflow refuses to replace `.env` or start Compose without it).
- **Rollout:** the workflow has no post-deploy HTTP smoke check or automatic rollback.
- **Database:** the upgrade path for existing MongoDB data has not been tested.

## Submit a pull request

Fork the repository, run the [development checks](#development-checks-and-dependency-baseline) and open a pull request against `main`.
