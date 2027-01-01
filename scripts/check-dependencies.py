#!/usr/bin/env python3
"""Exercise reliability and observability in a fresh, self-cleaning Compose project (Compose 2.24.4+)."""
import contextlib
import json
from pathlib import Path
import re
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from compose_project import (ROOT, exclusive, passwords, refuse_existing, run,
                             safe_app_log, stderr_tail)

PROJECT = "smallchop-local-dependency-check"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


ROUTES = {"/", "/shorten", "/r/{code}", "/livez", "/readyz", "unmatched"}


def sampled(request_id):
    """Mirrors the app's fixed 1% rule, which reads the first eight bytes of its random request ID."""
    return int(request_id[:16], 16) % 100 == 0


def expected_level(observation):
    """The level of the completion event the app owes a request, or None when it owes none."""
    status = observation["status"]
    if status >= 500:
        return "ERROR"
    if observation["failed_operations"]:
        return "WARN"
    if status < 300 and observation["path"] in ("/livez", "/readyz"):
        return None
    if not sampled(observation["request_id"]):
        return None
    return "WARN" if status == 429 else "INFO"


def check_request_logs(observations, logs):
    """Match each request with its completion event or expected absence; return the events matched."""
    events = {}
    for row in logs:
        if row.get("msg") == "http request completed":
            assert row["request_id"] not in events, "more than one completion event for a request"
            events[row["request_id"]] = row
        else:
            assert row.get("msg") != "dependency operation failed", \
                "a dependency failure was logged outside its request's completion event"
    matched = 0
    for observation in observations:
        path, level = observation["path"], expected_level(observation)
        row = events.get(observation["request_id"])
        if level is None:
            assert row is None, f"{path}: clean request was logged outside the sampling policy"
            continue
        assert row and row["status"] == observation["status"], f"{path}: missing/mismatched request log"
        assert row["level"] == level, f"{path}: logged at {row['level']}, expected {level}"
        assert row["handler_duration_seconds"] >= 0, f"{path}: negative duration"
        assert row["route"] in ROUTES, f"{path}: route label"
        failures = sorted(row.get("dependency_failures", []))
        assert failures == observation["failed_operations"], \
            f"{path}: dependency failures {failures}, expected {observation['failed_operations']}"
        matched += 1
    return matched


class Evidence:
    """Per-phase evidence. Counters and logs are only comparable within one app process lifetime."""

    def __init__(self):
        self.phases = []

    @property
    def current(self):
        return self.phases[-1]

    def requests(self, lifetime):
        return [row for phase in self.phases if phase["app_lifetime"] == lifetime for row in phase["requests"]]

    @contextlib.contextmanager
    def phase(self, name, lifetime):
        record = {"phase": name, "app_lifetime": lifetime, "result": "INCOMPLETE",
                  "requests": [], "metric_checks": []}
        self.phases.append(record)
        try:
            yield record
        except Exception as error:
            record.update(result="FAIL", error=str(error))
            raise
        record["result"] = "PASS"


def check_dependencies():
    evidence = Evidence()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory(prefix="smallchop-p2-") as temporary:
        work = Path(temporary)
        env = work / "test.env"
        settings = (ROOT / "deploy/env/local.env.example").read_text()
        settings = settings.replace("LOCAL_HTTP_PORT=8080", f"LOCAL_HTTP_PORT={port}")
        settings = settings.replace("172.30.80.", "172.30.82.")
        env.write_text(settings.replace("STARTUP_TIMEOUT=10s", "STARTUP_TIMEOUT=2s"))
        secrets = passwords(settings) + ["log-privacy-secret", "cache-offline#fragment"]
        override = work / "test.yml"
        override.write_text("services:\n" + "".join(
            f"  {service}:\n    env_file: !override [{json.dumps(str(env))}]\n"
            for service in ["app", "mongo", "redis"]
        ))
        command = ["docker", "compose", "--project-directory", str(ROOT), "--env-file", str(env),
                   "--project-name", PROJECT, "-f", "deploy/compose.local.yml", "-f", str(override)]

        def compose(*args):
            return run(command + list(args), timeout=180)

        refuse_existing(run, PROJECT)

        def request(path, status, destination=None, form=None, failed=(), budget=3.5):
            accepted = status if isinstance(status, tuple) else (status,)
            data = urllib.parse.urlencode({"url": form}).encode() if form else None
            req = urllib.request.Request(base + path, data=data)
            req.add_header("X-Request-ID", "caller-private-id")
            start = time.monotonic()
            try:
                response = opener.open(req, timeout=5)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                body = response.read().decode()
                actual, location = response.code, response.headers.get("Location")
                request_id = response.headers.get("X-Request-ID")
            elapsed = time.monotonic() - start
            row = {"path": path, "status": actual, "seconds": round(elapsed, 3), "request_id": request_id,
                   "failed_operations": sorted(failed)}
            evidence.current["requests"].append(row)
            assert re.fullmatch(r"[0-9a-f]{32}", request_id or ""), f"{path}: missing server request ID"
            assert actual in accepted, f"{path}: status {actual}, expected {status}"
            if destination is not None:
                assert location == destination, f"{path}: changed destination {location!r}"
            assert elapsed < budget, f"{path}: exceeded {budget}s dependency budget ({elapsed:.3f}s)"
            return row, body

        def wait_http():
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                try:
                    with opener.open(base, timeout=1) as response:
                        if response.code == 200:
                            return
                except (OSError, urllib.error.URLError):
                    pass
                time.sleep(0.2)
            raise RuntimeError("app did not serve HTTP after restart")

        def wait_ready():
            start = time.monotonic()
            while time.monotonic() - start < 15:
                row, _ = request("/readyz", (200, 503))
                if row["status"] == 200:
                    elapsed = time.monotonic() - start
                    assert elapsed <= 15, f"readiness took {elapsed:.3f}s to recover, over the 15s bound"
                    return round(elapsed, 3)
                row["failed_operations"] = ["mongo ping"]
                time.sleep(0.5)
            raise RuntimeError("readiness did not recover within 15s of MongoDB becoming healthy")

        def create(destination):
            _, body = request("/shorten", 200, form=destination)
            return re.search(r'href="/r/([^"]+)"', body).group(1)

        def redis(*args):
            return compose("exec", "-T", "redis", "sh", "-c",
                           'REDISCLI_AUTH="$REDIS_PASSWORD" exec redis-cli "$@"', "sh", *args)

        def mongo(js):
            return compose("exec", "-T", "mongo", "mongosh", "--quiet", "--eval",
                           'const appdb = db.getSiblingDB(process.env.MONGO_DB_NAME); '
                           'appdb.auth(process.env.MONGO_APP_USERNAME, process.env.MONGO_APP_PASSWORD); ' + js)

        def metrics_text():
            return compose("exec", "-T", "app", "wget", "-q", "-O", "-",
                           "http://127.0.0.1:9090/metrics")

        def metrics():
            samples = {}
            for line in metrics_text().splitlines():
                match = re.fullmatch(r'([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*?)\})? ([^ ]+)(?: .*)?', line)
                if not match:
                    continue
                labels = tuple(sorted(re.findall(r'([a-z_]+)="([^"]*)"', match[2] or "")))
                samples[(match[1], labels)] = float(match[3])
            return samples

        def value(samples, name, **labels):
            return samples.get(("smallchop_" + name, tuple(sorted(labels.items()))), 0)

        def check_delta(before, after, name, count, **labels):
            delta = value(after, name, **labels) - value(before, name, **labels)
            assert delta == count, f"{name} {labels}: delta {delta}, expected {count}"
            evidence.current["metric_checks"].append({"metric": name, "labels": labels, "delta": delta})

        def app_state():
            container = compose("ps", "-aq", "app")
            state = json.loads(run(["docker", "inspect", "--format", "{{json .State}}", container]))
            return {"container": container, "pid": state["Pid"], "started_at": state["StartedAt"],
                    "running": state["Running"], "exit_code": state["ExitCode"]}

        def running_process():
            state = app_state()
            assert state["running"], f"app is not running (exit code {state['exit_code']})"
            return state

        def assert_same_process(expected):
            current = running_process()
            evidence.current["app_process"] = current
            assert current == expected, f"app process changed: expected {expected}, found {current}"

        def app_logs():
            output = compose("logs", "--no-log-prefix", "app")
            return output, [json.loads(line) for line in output.splitlines() if line.startswith("{")]

        def check_safe_logs(lifetime):
            output, logs = app_logs()
            matched = check_request_logs(evidence.requests(lifetime), logs)
            assert not any(secret in output for secret in
                           ["log-privacy-secret", "cache-offline#fragment", "a%2Fb", "caller-private-id"]), \
                "private request data reached the app logs"
            return matched

        def assert_longurl_index():
            """The app's own lookup must use the index, not merely have one available."""
            state = json.loads(mongo(
                'const plan = appdb.urls.find({longURL: "https://example.com/absent"}).limit(1).explain("executionStats"); '
                'print(JSON.stringify({indexes: appdb.urls.getIndexes().map((index) => index.key), '
                'examined: Number(plan.executionStats.totalDocsExamined), plan: JSON.stringify(plan.queryPlanner.winningPlan)}))'))
            assert state["indexes"] == [{"_id": 1}, {"longURL": 1}], f"unexpected indexes {state['indexes']}"
            assert "IXSCAN" in state["plan"] and state["examined"] == 0, "longURL lookup does not use its index"

        def index_warnings():
            return [row for row in app_logs()[1] if row.get("msg", "").startswith("longURL index not confirmed")]

        def legacy_counts_unchanged():
            assert mongo('print(appdb.urls.findOne({_id:1}).accessCount)') == "7", "legacy access count changed"
            assert mongo('print(appdb.urls.countDocuments({_id: {$ne: 1}, accessCount: {$exists: true}}))') == "0", \
                "a new mapping gained a legacy access count"

        first = "https://example.com/a%2Fb?q=a%2Bb&x=2&x=1&token=log-privacy-secret#installation"
        second = "https://example.org/cache-offline#fragment"
        third = "https://example.net/after-mongo-recovery?q=1#section"
        log_count = 0

        result = {"result": "INCOMPLETE", "project": PROJECT}
        try:
            # Lifetime 1: one process survives both outages and both recoveries.
            with evidence.phase("baseline", 1):
                compose("up", "--build", "-d", "--wait", "--wait-timeout", "120")
                request("/livez", 200)
                request("/readyz", 200)
                request("/metrics", 404)  # Metrics are not routed through Caddy.
                assert_longurl_index()
                code = create(first)
                mongo('appdb.urls.updateOne({_id:1}, {$set:{accessCount:7}})')
                before = metrics()
                request("/r/" + code, 308, first)  # Cold read and fill.
                cold = metrics()
                check_delta(before, cold, "cache_reads_total", 1, outcome="miss")
                check_delta(before, cold, "cache_fills_total", 1, outcome="success")
                check_delta(before, cold, "dependency_failures_total", 0, dependency="redis", operation="get")
                request("/r/" + code, 308, first)  # Warm read.
                warm = metrics()
                check_delta(cold, warm, "cache_reads_total", 1, outcome="hit")
                check_delta(before, warm, "http_requests_total", 2, route="/r/{code}", method="GET", status_class="3xx")
                check_delta(before, warm, "http_request_duration_seconds_count", 2, route="/r/{code}", method="GET", status_class="3xx")
                assert value(warm, "http_request_duration_seconds_sum", route="/r/{code}", method="GET", status_class="3xx") >= 0, \
                    "negative duration sum"
                assert redis("GET", code) == first, "Redis holds a different destination"
                assert mongo('print(appdb.urls.findOne({_id:2}))') == "null", "unexpected second mapping"
                request("/r/999999", 404)
                before_absent = metrics()
                request("/r/999999", 404)
                after_absent = metrics()
                check_delta(before_absent, after_absent, "dependency_failures_total", 0, dependency="mongo", operation="find")
                check_delta(before_absent, after_absent, "cache_reads_total", 1, outcome="miss")
                original = running_process()  # The client is warmed; nothing has been disrupted yet.
                evidence.current["app_process"] = original

            with evidence.phase("redis_outage", 1):
                compose("stop", "redis")
                request("/livez", 200)
                request("/readyz", 200)  # Redis is optional.
                second_code = create(second)
                assert mongo('print("accessCount" in appdb.urls.findOne({_id:2}))') == "false", "new mapping has a count"
                offline = metrics()
                request("/r/" + second_code, 308, second, failed=("redis get", "redis set"), budget=1)
                fallback = metrics()
                check_delta(offline, fallback, "cache_reads_total", 1, outcome="error")
                check_delta(offline, fallback, "cache_fills_total", 1, outcome="error")
                check_delta(offline, fallback, "dependency_failures_total", 1, dependency="redis", operation="get")
                check_delta(offline, fallback, "dependency_failures_total", 1, dependency="redis", operation="set")
                assert_same_process(original)

            with evidence.phase("redis_recovery", 1):
                compose("up", "--no-deps", "-d", "--wait", "redis")
                before = metrics()
                request("/r/" + second_code, 308, second)  # Created during the outage, so never cached.
                filled = metrics()
                check_delta(before, filled, "cache_reads_total", 1, outcome="miss")
                check_delta(before, filled, "cache_fills_total", 1, outcome="success")
                check_delta(before, filled, "dependency_failures_total", 0, dependency="redis", operation="get")
                check_delta(before, filled, "dependency_failures_total", 0, dependency="redis", operation="set")
                assert redis("GET", second_code) == second, "Redis holds a different destination"
                request("/r/" + second_code, 308, second)
                check_delta(filled, metrics(), "cache_reads_total", 1, outcome="hit")
                assert_same_process(original)

            with evidence.phase("mongo_outage", 1):
                redis("DEL", code)  # Make the first mapping cold.
                compose("stop", "mongo")
                before = metrics()
                request("/livez", 200)
                request("/readyz", 503, failed=("mongo ping",))
                check_delta(before, metrics(), "dependency_failures_total", 1, dependency="mongo", operation="ping")
                request("/r/" + second_code, 308, second)  # Cached path needs no MongoDB.
                # Required storage is unavailable, not absent.
                request("/r/" + code, 503, failed=("mongo find",))
                request("/shorten", 503, form=third, failed=("mongo save",))
                failed = metrics()
                check_delta(before, failed, "cache_reads_total", 1, outcome="hit")
                check_delta(before, failed, "cache_reads_total", 1, outcome="miss")
                check_delta(before, failed, "cache_fills_total", 0, outcome="success")
                check_delta(before, failed, "dependency_failures_total", 1, dependency="mongo", operation="find")
                check_delta(before, failed, "dependency_failures_total", 1, dependency="mongo", operation="save")
                check_delta(before, failed, "http_requests_total", 1, route="/readyz", method="GET", status_class="5xx")
                check_delta(before, failed, "http_requests_total", 1, route="/r/{code}", method="GET", status_class="5xx")
                check_delta(before, failed, "http_requests_total", 1, route="/shorten", method="POST", status_class="5xx")
                assert_same_process(original)

            with evidence.phase("mongo_recovery", 1) as record:
                compose("up", "--no-deps", "-d", "--wait", "mongo")
                record["seconds_to_ready"] = wait_ready()
                assert redis("EXISTS", code) == "0", "lookup after recovery would not be cold"
                before = metrics()
                request("/r/" + code, 308, first)
                looked_up = metrics()
                check_delta(before, looked_up, "cache_reads_total", 1, outcome="miss")
                check_delta(before, looked_up, "cache_fills_total", 1, outcome="success")
                check_delta(before, looked_up, "dependency_failures_total", 0, dependency="mongo", operation="find")
                assert redis("GET", code) == first, "Redis holds a different destination"
                third_code = create(third)
                created = metrics()
                check_delta(looked_up, created, "dependency_failures_total", 0, dependency="mongo", operation="save")
                check_delta(looked_up, created, "http_requests_total", 1, route="/shorten", method="POST", status_class="2xx")
                request("/r/" + third_code, 308, third)
                legacy_counts_unchanged()
                assert_same_process(original)
                log_count += check_safe_logs(1)

            # Lifetime 2: a process started without Redis, separate from the recovery above.
            with evidence.phase("redis_offline_startup", 2):
                compose("stop", "redis")
                compose("up", "--no-deps", "--force-recreate", "-d", "app")
                wait_http()
                started_offline = running_process()
                evidence.current["app_process"] = started_offline
                assert started_offline["container"] != original["container"], "app was not recreated"
                request("/readyz", 200)
                assert_longurl_index()  # A restart leaves the existing index alone.
                assert not index_warnings(), "existing index caused a startup warning"
                before = metrics()
                request("/r/" + second_code, 308, second, failed=("redis get", "redis set"), budget=1)
                fallback = metrics()
                check_delta(before, fallback, "cache_reads_total", 1, outcome="error")
                check_delta(before, fallback, "cache_fills_total", 1, outcome="error")
                compose("up", "--no-deps", "-d", "--wait", "redis")
                redis("DEL", second_code)  # Redis may have persisted the earlier fill.
                before = metrics()
                request("/r/" + second_code, 308, second)
                filled = metrics()
                check_delta(before, filled, "cache_reads_total", 1, outcome="miss")
                check_delta(before, filled, "cache_fills_total", 1, outcome="success")
                request("/r/" + second_code, 308, second)
                check_delta(filled, metrics(), "cache_reads_total", 1, outcome="hit")
                assert redis("GET", second_code) == second, "Redis holds a different destination"
                assert_same_process(started_offline)
                log_count += check_safe_logs(2)

            # Lifetime 3: MongoDB is required at startup.
            with evidence.phase("required_mongo_startup", 3):
                compose("stop", "mongo")
                compose("up", "--no-deps", "--force-recreate", "-d", "app")
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    state = app_state()
                    if not state["running"]:
                        break
                    time.sleep(0.2)
                else:
                    raise RuntimeError("app did not exit within bounded required-Mongo startup")
                evidence.current["app_process"] = state
                assert state["exit_code"] != 0, "app exited successfully without MongoDB"
                assert any(row.get("msg") == "required MongoDB startup failed" for row in app_logs()[1]), \
                    "app exited for another reason"

            # Lifetime 4: persisted mappings, read from MongoDB rather than the cache.
            with evidence.phase("restored_startup", 4):
                compose("up", "--no-deps", "-d", "--wait", "mongo")
                mongo('appdb.urls.dropIndex("longURL_1")')  # Databases from older versions have no index.
                compose("up", "--no-deps", "--force-recreate", "-d", "app")
                wait_http()
                evidence.current["app_process"] = running_process()
                assert_longurl_index()
                request("/livez", 200)
                request("/readyz", 200)
                redis("DEL", code, third_code)
                request("/r/" + code, 308, first)
                request("/r/" + third_code, 308, third)
                legacy_counts_unchanged()
                log_count += check_safe_logs(4)

            # Lifetime 5: a failed index build slows link creation but must not stop the app.
            with evidence.phase("index_failure_startup", 5):
                mongo('appdb.urls.dropIndex("longURL_1"); '
                      'appdb.urls.createIndex({longURL: 1}, {name: "longURL_1", sparse: true})')
                compose("up", "--no-deps", "--force-recreate", "-d", "app")
                wait_http()
                evidence.current["app_process"] = running_process()
                assert len(index_warnings()) == 1, "conflicting index did not log exactly one warning"
                request("/readyz", 200)
                assert create(third) == third_code, "existing link was not reused"
                request("/r/" + third_code, 308, third)
                log_count += check_safe_logs(5)

            result = {"result": "PASS", "project": PROJECT, "correlated_logs": log_count,
                      "health_dependency_contract": True, "private_metrics_listener": True,
                      "optional_redis_startup": True, "required_mongo_startup_bounded": True,
                      "longurl_index_created_and_used": True, "index_failure_keeps_serving": True,
                      "cache_recovery_without_app_restart": True, "mongo_recovery_without_app_restart": True,
                      "legacy_count_unchanged": True}
        except Exception as error:
            diagnostics = {}
            captures = {"app_process": app_state,
                        "metrics": lambda: [line for line in metrics_text().splitlines()
                                            if line.startswith("smallchop_") and "_bucket{" not in line],
                        "app_log": lambda: safe_app_log(
                            compose("logs", "--no-log-prefix", "--tail", "50", "app"), secrets)}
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
                # Preserve partial CI evidence on assertion errors; PASS requires cleanup too.
                result["phases"] = evidence.phases
                print(json.dumps(result, indent=2))


def main():
    with exclusive(PROJECT):
        check_dependencies()


if __name__ == "__main__":
    main()
