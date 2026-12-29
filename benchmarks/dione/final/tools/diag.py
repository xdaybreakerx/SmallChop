#!/usr/bin/env python3
"""One diagnostic run (EXPERIMENTAL). Usage: diag.py ROOT OUTPUT SINK_RATE(-1|0|n) DRIVER(sink|compose) MODE REDIS(up|down) RPS SECONDS MONGO(0|1)"""
import argparse, json, re, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
root, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
slow_rate, driver, mode, redis_state = float(sys.argv[3]), sys.argv[4], sys.argv[5], sys.argv[6]
RPS, seconds, mongo_phase = int(sys.argv[7]), int(sys.argv[8]), sys.argv[9] == "1"
checkout = root / "cand-diag"
sys.path.insert(0, str(checkout / "benchmarks"))
import suite  # noqa: E402

output.mkdir(parents=True)
work = Path(tempfile.mkdtemp(prefix="s", dir=root / "tmp"))
sock, rate_file, stats_file = work / "sink.sock", work / "rate", work / "stats.json"
rate_file.write_text("-1")
sink = subprocess.Popen([sys.executable, "-I", str(root / "tools/sink.py"), str(sock), str(rate_file), str(stats_file)])
while not (sock.exists() and stats_file.exists()):
    time.sleep(0.05)

rows = suite.fixtures(1000)
fixture_file = output / "fixtures.json"
fixture_file.write_text(json.dumps(rows))
args = argparse.Namespace(project="smallchop-local-benchmark-dione39d", ingress="direct", rates=[RPS], dataset=1000,
                          caddy_cpus=None, k6=str(root / "k6/k6"), current_rate=RPS, vus=1000, timeout_ms=3000)
stack = suite.Stack(args, work, output)
if driver == "sink":
    options = {"syslog-address": f"unix://{sock}", "cache-disabled": "true"}
    if mode == "non-blocking":
        options.update({"mode": "non-blocking", "max-buffer-size": "4m"})
    override = work / "logging.yml"
    override.write_text(json.dumps({"services": {"app": {"logging": {"driver": "syslog", "options": options}}}}))
    stack.prefix.extend(["-f", str(override)])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def get(path):
    began = time.monotonic()
    try:
        response = opener.open(stack.target + path, timeout=5)
    except urllib.error.HTTPError as error:
        response = error
    except OSError as error:
        return dict(status=0, location=None, seconds=time.monotonic() - began, error=type(error).__name__)
    with response:
        return dict(status=response.code, location=response.headers.get("Location"), seconds=time.monotonic() - began)


def sink_stats():
    return json.loads(stats_file.read_text())


def drain():
    rate_file.write_text("-1")
    last, since, deadline = None, time.monotonic(), time.monotonic() + 40
    while time.monotonic() < deadline:
        now = sink_stats()["bytes"]
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since > 3:
            return
        time.sleep(0.3)


def execapp(*command, timeout=8):
    try:
        r = subprocess.run(["docker", "exec", app, *command], capture_output=True, text=True, timeout=timeout)
        return r.stdout if r.returncode == 0 else None
    except subprocess.TimeoutExpired:
        return None


def goroutines(text):
    total = int(re.search(r"total (\d+)", text)[1])
    blocked = 0
    for block in text.split("\n\n"):
        head = re.search(r"^(\d+) @", block, re.M)
        if head and "log/slog.(*commonHandler).handle" in block:
            blocked += int(head[1])
    return total, blocked


CG = Path("/sys/fs/cgroup/system.slice")


def cgroup(name):
    return (CG / f"docker-{app}.scope" / name).read_text()


def cpu():
    return {a: int(b) for a, b in (l.split() for l in cgroup("cpu.stat").splitlines())}


def dockerd_memory():
    return int((CG / "docker.service/memory.current").read_text())


def state():
    status = execapp("cat", "/proc/1/status") or ""
    dump = execapp("wget", "-T", "5", "-qO-", "http://127.0.0.1:6060/debug/pprof/goroutine?debug=1")
    s = {k: int(v) for k, v in re.findall(r"^(VmRSS|Threads):\s+(\d+)", status, re.M)}
    s.update(memory=int(cgroup("memory.current")), dockerd_memory=dockerd_memory())
    if dump:
        s["goroutines"], s["blocked"] = goroutines(dump)
    return s, dump


samples, stop = [], threading.Event()


def sample():
    start = time.monotonic()
    while not stop.wait(2):
        s, dump = state()
        s.update(t=round(time.monotonic() - start, 1), sink_bytes=sink_stats()["bytes"])
        if dump and s["goroutines"] > max([x.get("goroutines", 0) for x in samples], default=0):
            (output / "goroutines-peak.txt").write_text(dump[:60000])
        began = time.monotonic()
        s["livez_ok"] = execapp("wget", "-T", "2", "-qO-", "http://127.0.0.1:8080/livez") is not None
        s["livez_seconds"] = round(time.monotonic() - began, 3)
        samples.append(s)


def metrics():
    return execapp("wget", "-T", "10", "-qO-", "http://127.0.0.1:9090/metrics", timeout=15)


def series(text, prefix):
    return sum(float(l.split()[-1]) for l in text.splitlines() if l.startswith(prefix))


def native(before, after):
    names = dict(redirect_3xx='smallchop_http_requests_total{method="GET",route="/r/{code}",status_class="3xx"}',
                 redirect_5xx='smallchop_http_requests_total{method="GET",route="/r/{code}",status_class="5xx"}',
                 redis_get_fail='smallchop_dependency_failures_total{dependency="redis",operation="get"}',
                 redis_set_fail='smallchop_dependency_failures_total{dependency="redis",operation="set"}',
                 mongo_find_fail='smallchop_dependency_failures_total{dependency="mongo",operation="find"}',
                 cache_hit='smallchop_cache_reads_total{outcome="hit"}', cache_read_error='smallchop_cache_reads_total{outcome="error"}',
                 cache_fill_error='smallchop_cache_fills_total{outcome="error"}')
    return {k: series(after, v) - series(before, v) for k, v in names.items()}


def histogram(text):
    buckets, total, count = {}, 0.0, 0.0
    for line in text.splitlines():
        if 'route="/r/{code}"' not in line:
            continue
        name, value = line.split("{", 1)[0], float(line.split()[-1])
        if name == "smallchop_http_request_duration_seconds_bucket":
            le = float(re.search(r'le="([^"]+)"', line)[1])
            buckets[le] = buckets.get(le, 0) + value
        elif name == "smallchop_http_request_duration_seconds_sum":
            total += value
        elif name == "smallchop_http_request_duration_seconds_count":
            count += value
    return buckets, total, count


def handler(before, after):
    (b0, s0, c0), (b1, s1, c1) = histogram(before), histogram(after)
    count = c1 - c0
    result = dict(count=count, mean_ms=1000 * (s1 - s0) / count if count else None)
    for q in (.5, .95, .99):
        low, previous = 0.0, 0.0
        for le in sorted(b1):
            cumulative = b1[le] - b0.get(le, 0)
            if count and cumulative >= q * count:
                width = (le - low) if le != float("inf") else 0
                result[f"p{int(q * 100)}_ms"] = 1000 * (low + width * ((q * count - previous) / max(cumulative - previous, 1)))
                break
            low, previous = le, cumulative
    return result


def mongo_reads():
    return int(stack.mongo("const d = admin.getSiblingDB(process.env.MONGO_DB_NAME); "
                           "print(Number(d.urls.aggregate([{$collStats:{latencyStats:{}}}]).toArray()[0].latencyStats.reads.ops));"))


def ticks():
    return [int(x) for x in Path("/proc/stat").read_text().split("\n")[0].split()[1:]]


def compose_log_lines(since):
    r = subprocess.run(["docker", "logs", "--since", since, app], capture_output=True, text=True, timeout=60)
    text = r.stdout + r.stderr
    return dict(completion_lines=text.count('"http request completed"'), warn=text.count('"level":"WARN"'),
                error=text.count('"level":"ERROR"'), bytes=len(text.encode()))


def exact_pass():
    bad = 0
    for row in rows:
        r = get("/r/" + row["code"])
        bad += r["status"] != 308 or r["location"] != row["destination"]
    return bad


result = dict(sink_rate=slow_rate, driver=driver, mode=mode, redis=redis_state, rps=RPS, seconds=seconds)
try:
    stack.start()
    stack.configure("mongo-redis")
    with stack.env_file.open("a") as f:
        f.write("GODEBUG=gctrace=1\n")
    stack.compose("up", "--no-deps", "--force-recreate", "-d", "--wait", "--wait-timeout", "60", "app")
    stack.seed(rows)
    stack.redis("FLUSHDB")
    stack.warm_all(rows)
    app = stack.compose("ps", "-q", "app")
    result["log_config"] = json.loads(stack.run(["docker", "inspect", "--format", "{{json .HostConfig.LogConfig}}", app]))
    result["image"] = stack.run(["docker", "inspect", "--format", "{{.Image}}", app])
    suite.workload(args, stack, fixture_file, output / "warmup", "warmup", 5)
    if redis_state == "down":
        stack.compose("stop", "redis")
    drain()
    reads_before, before, sink_before, cpu_before = mongo_reads(), metrics(), sink_stats(), cpu()
    result["idle_state"], _ = state()
    idle_before = ticks()
    since = f"{time.time():.3f}"
    rate_file.write_text(str(slow_rate))
    thread = threading.Thread(target=sample)
    thread.start()
    try:
        began = time.monotonic()
        result["k6_exit"] = suite.workload(args, stack, fixture_file, output / "load", "load", seconds)
        result["load_wall_seconds"] = time.monotonic() - began
        cpu_after, sink_end, idle_after = cpu(), sink_stats(), ticks()
    finally:
        stop.set()
        thread.join()
    drain()
    time.sleep(2)
    after, sink_after, reads_after = metrics(), sink_stats(), mongo_reads()
    result["after_state"], _ = state()
    if driver == "compose":
        result["delivered"] = compose_log_lines(since)
    else:
        result["delivered"] = {k: sink_after[k] - sink_before[k] for k in ("completion_lines", "warn", "bytes")}
    d = [b - a for a, b in zip(idle_before, idle_after)]
    values = {k: v["values"] for k, v in json.loads((output / "load/summary.json").read_text())["metrics"].items()}
    result.update(
        client_success_ms=values.get("successful_redirect_duration"), client_all_ms=values.get("http_req_duration"),
        requests=values["http_reqs"]["count"], successful=values["successful_redirects"]["count"],
        transport_errors=values["transport_errors"]["count"], server_errors=values["server_error_redirects"]["count"],
        dropped=values.get("dropped_iterations", {}).get("count", 0), handler=handler(before, after),
        native=native(before, after), mongo_reads=reads_after - reads_before - 1,
        sink_bytes_during_load=sink_end["bytes"] - sink_before["bytes"],
        app_cpu_s=(cpu_after["usage_usec"] - cpu_before["usage_usec"]) / 1e6,
        throttled_s=(cpu_after["throttled_usec"] - cpu_before["throttled_usec"]) / 1e6,
        memory_peak=int(cgroup("memory.peak")), host_idle_pct=100 * d[3] / sum(d[:8]), samples=samples)

    recovery = result["recovery"] = {}
    if redis_state == "down":
        started = time.monotonic()
        stack.compose("up", "--no-deps", "-d", "--wait", "redis")
        recovery["redis_restart_seconds"] = time.monotonic() - started
    recovery["first_pass_bad"] = exact_pass()
    before, reads = metrics(), mongo_reads()
    recovery["second_pass_bad"] = exact_pass()
    recovery["second_pass_native"] = native(before, metrics())
    recovery["second_pass_mongo_reads"] = mongo_reads() - reads - 1
    recovery["state"], _ = state()
    recovery["restarts"] = stack.run(["docker", "inspect", "--format", "{{.RestartCount}}", app])

    if mongo_phase:
        m = result["mongo_outage"] = {}
        drain()
        cold, cached = rows[0], rows[1]
        stack.redis("DEL", cold["code"])
        stack.compose("stop", "mongo")
        before, sink_before = metrics(), sink_stats()
        since = f"{time.time():.3f}"
        rate_file.write_text(str(slow_rate))
        r = get("/r/" + cached["code"])
        m["cached_exact"] = r["status"] == 308 and r["location"] == cached["destination"]
        runs = [get("/r/" + cold["code"]) for _ in range(50)]
        m["cold_statuses"] = sorted({x["status"] for x in runs})
        m["cold_max_seconds"] = max(x["seconds"] for x in runs)
        m["readyz"], m["livez"] = get("/readyz"), get("/livez")
        m["native"] = native(before, metrics())
        drain()
        if driver == "compose":
            m["delivered"] = compose_log_lines(since)
        else:
            m["delivered"] = {k: sink_stats()[k] - sink_before[k] for k in ("completion_lines", "warn", "bytes")}
        started = time.monotonic()
        stack.compose("up", "--no-deps", "-d", "--wait", "mongo")
        while get("/readyz")["status"] != 200 and time.monotonic() - started < 60:
            time.sleep(0.5)
        m["restore_to_ready_seconds"] = time.monotonic() - started
        r = get("/r/" + cold["code"])
        m["recovered_exact"] = r["status"] == 308 and r["location"] == cold["destination"]
        m["restarts"] = stack.run(["docker", "inspect", "--format", "{{.RestartCount}}", app])
finally:
    rate_file.write_text("-1")
    try:
        stack.close()
        result["cleanup"] = "completed"
    finally:
        sink.kill()
        sink.wait()
        (output / "diag.json").write_text(json.dumps(result, indent=2) + "\n")
