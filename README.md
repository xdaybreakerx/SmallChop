# SmallChop

SmallChop is a containerized Go URL shortener with an HTMX interface, MongoDB persistence, Redis caching, and Caddy ingress. It runs one Go application service alongside its database, cache, and reverse proxy using Docker Compose.

The project demonstrates HTTP request handling, cache-aside reads, proxy trust configuration, and repeatable local development. Tests and local integration checks cover the behavior described below.

For setup and troubleshooting, see the [contribution guide](CONTRIBUTING.md#running-locally).

## Stack

| Component | Role |
| --- | --- |
| Go | HTTP handlers, short-code encoding, and repository integration |
| HTMX and Go templates | Form submission and server-rendered results |
| MongoDB | Persistent URL mappings and sequential IDs |
| Redis | Cached redirect destinations with a one-hour TTL |
| Caddy | Public ingress and production TLS; loopback HTTP locally |
| Docker Compose | Single-host application and dependency deployment |
| GitHub Actions | Formatting, lint, race tests, fuzz checks, and manual delivery workflow |

Version details and development commands are in the [contribution guide](CONTRIBUTING.md#development-checks-and-dependency-baseline).

## Architecture and request flow

Caddy is the only service with published host ports. A dedicated proxy network connects it to the Go application; MongoDB and Redis use the backend network. The app trusts forwarded client identity only from Caddy's configured IP.

| Route | Behavior |
| --- | --- |
| `GET /` | Renders the shortening form |
| `POST /shorten` | Validates one destination, stores or reuses a MongoDB mapping, and returns a link using the configured public origin |
| `GET /r/{code}` | Resolves a destination from Redis or MongoDB and returns a 308 redirect |

Redis caches destinations loaded from MongoDB. Cache hits return the destination directly; cache misses or cache errors use one MongoDB lookup and a best-effort cache fill. Missing mappings return 404, and unavailable storage returns 503.

The diagrams below provide an overview of the components and routes.

![Component overview](docs/assets/high-level.png)

![Application routes](docs/assets/routes.png)

The deployment configuration uses Docker Compose for a single host. Keeping one Go application alongside its database, cache, and reverse proxy makes the deployment proportionate to this project's scope.

## Verified behavior

- Real handler and route tests cover URL creation, redirects, invalid inputs, body limits, and unsupported methods. Valid HTTP(S) destinations retain their escaping, query strings, and fragments. Generated links use an explicit public origin rather than the request's Host header.
- Short-code tests cover canonical positive IDs, invalid characters, overflow, and round trips; CI also runs bounded fuzz checks.
- Creation and redirects have separate configurable limits. Middleware tests and an isolated Caddy integration check verified independent client allowances and resistance to forged forwarding headers from untrusted peers.
- Fresh local Compose startup, create/redirect smoke checks through Caddy, and persistence across a retained-volume restart were verified in disposable projects. Local startup checks cover authenticated dependencies and HTTP availability.

See the [request contract and configuration](CONTRIBUTING.md#request-behavior-and-configuration) for exact limits and status behavior, and the [local smoke commands](CONTRIBUTING.md#running-locally) to reproduce the basic flow.

## Benchmarks and reliability

[The Dione study](benchmarks/dione/README.md) compares the baseline, full request logging and sampled logging. All 24 final runs passed correctness and load checks. Tail latency still exceeded the predeclared regression thresholds at 5,000 and 11,000 requests/s.

During a simulated Redis outage with stalled log output, all 60,002 redirects succeeded across two runs, while about 48% of warnings were lost. The [operations guide](OPERATIONS.md) explains Docker logging, metrics and recovery checks.

## CI and delivery

[CI](.github/workflows/go-ci.yml) runs on pull requests and pushes to `main`. It rejects Go formatting changes, validates local Compose configuration and helper syntax, runs golangci-lint, `go vet`, race-enabled tests and the script unit tests, and exercises bounded encoding/decoding fuzz targets. Coverage is uploaded as a diagnostic artifact. Local commit hooks run formatting, lint, and tests.

[CD](.github/workflows/go-cd.yml) requires manual dispatch. It builds and publishes a Docker Hub image, then connects to the configured host, pulls `main` and the image, appends environment configuration, and restarts the Compose stack.

See the [deployment configuration](CONTRIBUTING.md#deployment-configuration) for environment setup and Compose commands.

## Repository layout

```text
cmd/server/                 Application entry point
internal/                   Go packages, tests, and HTML templates
deploy/
  docker-compose.yml        Production Compose configuration
  compose.local.yml         Disposable local Compose configuration
  caddy/                    Production and local Caddyfiles
  mongo/                    MongoDB initialization script
  env/                      Example environment files
scripts/                    Local lifecycle and HTTP smoke helpers
docs/assets/                Published architecture diagrams
docs/bruno/                 API request collection
.github/workflows/          CI and manual CD
.husky/hooks/               Local commit checks
Dockerfile                  Application image build
CONTRIBUTING.md             Setup, configuration, checks, and contribution guidance
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup, configuration, troubleshooting, and pull request guidance.

## References and further reading

- The [tutorial by Annis Souames](https://getstream.io/blog/url-shortener/) informed the original HTMX, Go, and Redis implementation.
- This [discussion of bijective functions](https://stackoverflow.com/questions/742013/how-do-i-create-a-url-shortener) informed the short-code algorithm.
- This [Caddy and Nginx comparison by Tyler Langlois](https://blog.tjll.net/reverse-proxy-hot-dog-eating-contest-caddy-vs-nginx/) provides further reading on reverse proxy tradeoffs.
