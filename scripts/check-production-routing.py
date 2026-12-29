#!/usr/bin/env python3
"""Check production routing and exposure in a local, self-cleaning Compose project (Compose 2.24.4+).

The production Caddyfile is mounted unmodified. A .test host with EMAIL=internal makes its
`tls {$EMAIL}` line use Caddy's internal CA, so no public certificate is requested.
"""
import http.client
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.parse

from compose_project import (ROOT, exclusive, passwords, refuse_existing, run,
                             safe_app_log, sanitize, stderr_tail)

PROJECT = "smallchop-local-routing-check"
HOST = "smallchop.test"
CADDY_ROOT_CERT = "/data/caddy/pki/authorities/local/root.crt"


class LoopbackTLS(http.client.HTTPSConnection):
    """Dial loopback while sending and verifying the local test host name."""

    def __init__(self, port, context):
        super().__init__(HOST, port, timeout=5, context=context)
        self.tls_context = context

    def connect(self):
        raw = socket.create_connection(("127.0.0.1", self.port), self.timeout)
        self.sock = self.tls_context.wrap_socket(raw, server_hostname=HOST)


def settings():
    """Disposable values only; the root .env is never read."""
    lines = (ROOT / "deploy/env/local.env.example").read_text().splitlines()
    values = dict(line.split("=", 1) for line in lines if line and not line.startswith(("#", "LOCAL_")))
    values.update(DOMAIN_NAME=HOST, EMAIL="internal", PUBLIC_BASE_URL=f"https://{HOST}",
                  PROXY_SUBNET="172.30.84.0/29", PROXY_IP="172.30.84.2", APP_PROXY_IP="172.30.84.3",
                  METRICS_LISTEN_ADDR="")
    return values


def check_publication(config):
    """Only Caddy may publish host ports; both app listeners stay private."""
    services = config["services"]
    published = {name: sorted(port["target"] for port in service["ports"])
                 for name, service in services.items() if service.get("ports")}
    assert published == {"caddy": [80, 443]}, f"unexpected published ports: {published}"
    host_network = [name for name, service in services.items() if service.get("network_mode") == "host"]
    assert not host_network, f"services on the host network: {host_network}"


def app_traffic(metrics):
    """Application request counters, keyed by their label set."""
    return {labels: float(count) for labels, count in
            re.findall(r"^smallchop_http_requests_total\{(.*)\} (\S+)$", metrics, re.MULTILINE)}


def overrides(env):
    env_file = f"    env_file: !override [{json.dumps(str(env))}]\n"
    environment = "services:\n" + "".join(f"  {name}:\n{env_file}" for name in ["caddy", "app", "mongo", "redis"])
    # Test-only changes: a free loopback port, and Mongo readiness before the app's required probe.
    runtime = '''services:
  caddy:
    ports: !override ["127.0.0.1::443"]
  app:
    depends_on: !override
      mongo: {condition: service_healthy}
      redis: {condition: service_started}
  mongo:
    # Match compose.local.yml. MongoDB 9.0.2 rejects the hosted Ubuntu kernel (SERVER-131779).
    image: mongo:9.0.9
    healthcheck:
      test:
        - CMD-SHELL
        - >-
          mongosh --quiet --host mongo --username "$$MONGO_APP_USERNAME"
          --password "$$MONGO_APP_PASSWORD" --authenticationDatabase "$$MONGO_DB_NAME"
          "$$MONGO_DB_NAME" --eval 'if (!db.runCommand({ping: 1}).ok) quit(1)'
      interval: 2s
      timeout: 5s
      start_period: 10s
      retries: 30
'''
    return environment, runtime


def check_routing():
    checks = []
    with tempfile.TemporaryDirectory(prefix="smallchop-routing-") as temporary:
        work = Path(temporary)
        values = settings()
        env = work / "test.env"
        env.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
        secrets = passwords(env.read_text())
        files = [work / "env.yml", work / "runtime.yml"]
        for path, content in zip(files, overrides(env)):
            path.write_text(content)
        # Shell variables outrank --env-file, so set every one of them explicitly.
        process_env = {**os.environ, **values}
        command = ["docker", "compose", "--project-directory", str(ROOT), "--env-file", str(env),
                   "--project-name", PROJECT, "-f", "deploy/docker-compose.yml", "-f", str(files[0])]
        production = list(command)
        command += ["-f", str(files[1])]

        def compose(*args):
            return run(command + list(args), timeout=240, env=process_env)

        refuse_existing(run, PROJECT)

        def passed(description):
            checks.append(description)

        def internal(url):
            # Redis sits on the backend network only, like a probe or collector would.
            return compose("exec", "-T", "redis", "wget", "-q", "-T", "5", "-O", "-", url)

        def traffic():
            return app_traffic(internal("http://app:9090/metrics"))

        result = {"result": "INCOMPLETE", "project": PROJECT}
        try:
            check_publication(json.loads(run(production + ["config", "--format", "json"], env=process_env)))
            passed("production Compose publishes only Caddy ports 80 and 443")

            compose("up", "--build", "-d", "--wait", "--wait-timeout", "180")
            port = int(compose("port", "caddy", "443").rsplit(":", 1)[1])
            context = None

            def request(path, method="GET", form=None):
                body = urllib.parse.urlencode({"url": form}) if form else None
                headers = {"Host": HOST}
                if form:
                    headers["Content-Type"] = "application/x-www-form-urlencoded"
                connection = LoopbackTLS(port, context)
                try:
                    connection.request(method, path, body=body, headers=headers)
                    response = connection.getresponse()
                    return response.status, response.headers, response.read().decode()
                finally:
                    connection.close()

            deadline = time.monotonic() + 30
            while True:
                cause = None
                try:
                    # Trust only this disposable CA; it appears once Caddy has issued locally.
                    context = ssl.create_default_context(cadata=compose("exec", "-T", "caddy", "cat", CADDY_ROOT_CERT))
                    status, headers, body = request("/livez")
                    if status == 200:
                        break
                    failure = f"status {status}"
                except (OSError, http.client.HTTPException, subprocess.CalledProcessError) as error:
                    failure, cause = type(error).__name__, error
                if time.monotonic() > deadline:
                    raise RuntimeError(f"/livez through Caddy did not become ready: {failure}") from cause
                time.sleep(0.5)
            assert body == "live\n" and headers.get("X-Request-ID"), "/livez was not answered by the app"
            passed("/livez is served by the app through Caddy")

            for method in ["GET", "HEAD"]:
                status, headers, _ = request("/readyz", method)
                assert status == 404, f"{method} /readyz through Caddy: status {status}"
                assert not headers.get("X-Request-ID"), f"{method} /readyz reached the app"
            assert not any('route="/readyz"' in labels for labels in traffic()), "the app counted a readiness probe"
            passed("/readyz returns 404 from Caddy without an app probe")

            status, _, body = request("/metrics")
            assert status == 404 and "smallchop_" not in body, f"/metrics through Caddy: status {status}"
            passed("/metrics returns 404 through Caddy")

            status, _, body = request("/")
            assert status == 200 and "<form" in body, f"/ through Caddy: status {status}"
            destination = "https://example.com/a%2Fb?q=a%2Bb#routing"
            status, _, body = request("/shorten", "POST", destination)
            assert status == 200, f"/shorten through Caddy: status {status}"
            code = re.search(r'href="/r/([^"]+)"', body).group(1)
            status, headers, _ = request("/r/" + code)
            assert status == 308 and headers.get("Location") == destination, f"redirect through Caddy: status {status}"
            passed("form, creation and redirect work through Caddy")

            assert internal("http://app:8080/readyz") == "ready", "internal readiness probe failed"
            before = traffic()
            readiness = sum(count for labels, count in before.items() if 'route="/readyz"' in labels)
            assert readiness == 1, f"expected only the internal readiness probe, counted {readiness}"
            passed("readiness and metrics are served on the internal network")
            assert traffic() == before, "metrics scrapes changed application traffic counters"
            passed("metrics scrapes do not count as application traffic")

            ports = json.loads(run(["docker", "inspect", "--format", "{{json .NetworkSettings.Ports}}",
                                    compose("ps", "-q", "app")]))
            assert not any(ports.values()), f"app publishes host ports: {ports}"
            passed("the running app publishes no host port")
            result = {"result": "PASS", "project": PROJECT}
        except Exception as error:
            diagnostics = {}
            captures = {"app_log": lambda: safe_app_log(
                            compose("logs", "--no-log-prefix", "--tail", "50", "app"), secrets),
                        "caddy_log": lambda: sanitize(
                            compose("logs", "--no-color", "--tail", "50", "caddy"), secrets).splitlines()}
            for name, capture in captures.items():
                try:
                    diagnostics[name] = capture()
                except Exception as failure:  # Never replace the original error.
                    diagnostics[name] = f"unavailable: {type(failure).__name__}"
            result.update(result="FAIL", error=str(error), stderr_tail=stderr_tail(error, secrets),
                          diagnostics=diagnostics)
            raise
        finally:
            try:
                compose("down", "--volumes")  # Only this newly created disposable project.
                result["cleanup"] = "completed"
            except Exception as failure:
                result.update(result="FAIL", cleanup="failed",
                              cleanup_stderr_tail=stderr_tail(failure, secrets))
                raise
            finally:
                result["checks"] = checks
                print(json.dumps(result, indent=2))


def main():
    with exclusive(PROJECT):
        check_routing()


if __name__ == "__main__":
    main()
