#!/usr/bin/env python3
"""Part B: one backpressure point. Usage: slow.py ROOT CHECKOUT CELL RATE_BYTES(-1|0|n) MODE(blocking|non-blocking) OUTPUT [seconds]"""
import json, re, subprocess, sys, threading, time, argparse, tempfile
from pathlib import Path

sys.dont_write_bytecode = True
root, checkout, cell, slow_rate, mode, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3], float(sys.argv[4]), sys.argv[5], Path(sys.argv[6]).resolve()
seconds = int(sys.argv[7]) if len(sys.argv) > 7 else 30
RPS = 1000
sys.path.insert(0, str(checkout / "benchmarks"))
import suite  # noqa: E402

output.mkdir(parents=True)
work = Path(tempfile.mkdtemp(prefix="s", dir=root / "tmp"))
sock, rate_file, stats_file = work / "sink.sock", work / "rate", work / "stats.json"
rate_file.write_text("-1")
sink = subprocess.Popen([sys.executable, "-I", str(root / "tools/sink.py"), str(sock), str(rate_file), str(stats_file)])
while not sock.exists():
    time.sleep(0.05)
options = {"syslog-address": f"unix://{sock}", "cache-disabled": "true"}
if mode == "non-blocking":
    options.update({"mode": "non-blocking", "max-buffer-size": "4m"})
override = work / "logging.yml"
override.write_text(json.dumps({"services": {"app": {"logging": {"driver": "syslog", "options": options}}}}))

rows = suite.fixtures(1000)
fixture_file = output / "fixtures.json"
fixture_file.write_text(json.dumps(rows))
args = argparse.Namespace(project="smallchop-local-benchmark-dione39-slow", ingress="direct", rates=[RPS], dataset=1000,
                          caddy_cpus=None, k6=str(root / "k6/k6"), current_rate=RPS, vus=1000, timeout_ms=3000)
stack = suite.Stack(args, work, output)
stack.prefix.extend(["-f", str(override)])


def sink_stats():
    return json.loads(stats_file.read_text())


def drain():
    rate_file.write_text("-1")
    last, since, deadline = None, time.monotonic(), time.monotonic() + 40
    while time.monotonic() < deadline:
        now = sink_stats()["bytes"]
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since > 2:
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
    blocked = dict(log_write=0, log_mutex=0)
    for block in text.split("\n\n"):
        head = re.search(r"^(\d+) @", block, re.M)
        if head and "log/slog.(*commonHandler).handle" in block:
            blocked["log_mutex" if "Mutex).Lock" in block else "log_write"] += int(head[1])
    return total, blocked


def cgroup(name):
    return (Path("/sys/fs/cgroup/system.slice") / f"docker-{app}.scope" / name).read_text()


def cpu():
    return {a: int(b) for a, b in (l.split() for l in cgroup("cpu.stat").splitlines())}


def proc_status():
    text = execapp("cat", "/proc/1/status") or ""
    return {k: int(v) for k, v in re.findall(r"^(VmRSS|Threads):\s+(\d+)", text, re.M)}


samples, stop = [], threading.Event()


def sample():
    start = time.monotonic()
    while not stop.wait(2):
        s = dict(t=round(time.monotonic() - start, 1), sink_bytes=sink_stats()["bytes"], memory=int(cgroup("memory.current")), **proc_status())
        dump = execapp("wget", "-T", "5", "-qO-", "http://127.0.0.1:6060/debug/pprof/goroutine?debug=1")
        if dump:
            s["goroutines"], s["blocked"] = goroutines(dump)
            if not samples or s["goroutines"] > max(x.get("goroutines", 0) for x in samples):
                (output / "goroutines-peak.txt").write_text(dump[:60000])
        began = time.monotonic()
        s["livez_ok"] = execapp("wget", "-T", "2", "-qO-", "http://127.0.0.1:8080/livez") is not None
        s["livez_seconds"] = round(time.monotonic() - began, 3)
        samples.append(s)


def metrics():
    return execapp("wget", "-T", "10", "-qO-", "http://127.0.0.1:9090/metrics", timeout=15)


def histogram(text):
    buckets, total, count = {}, 0.0, 0.0
    for line in text.splitlines():
        if 'route="/r/{code}"' not in line:
            continue
        name, value = line.split("{", 1)[0], float(line.split()[-1])
        if name == "smallchop_http_request_duration_seconds_bucket":
            le = re.search(r'le="([^"]+)"', line)[1]
            buckets[float(le)] = buckets.get(float(le), 0) + value
        elif name.endswith("_sum"):
            total += value
        elif name.endswith("_count"):
            count += value
    return buckets, total, count


def handler(before, after):
    b0, s0, c0 = histogram(before)
    b1, s1, c1 = histogram(after)
    count = c1 - c0
    result = dict(count=count, mean_ms=1000 * (s1 - s0) / count if count else None)
    for q in (.5, .95, .99):
        previous_le, previous = 0.0, 0.0
        for le in sorted(b1):
            cumulative = b1[le] - b0.get(le, 0)
            if cumulative >= q * count:
                width = (le - previous_le) if le != float("inf") else 0
                result[f"p{int(q * 100)}_ms"] = 1000 * (previous_le + width * ((q * count - previous) / max(cumulative - previous, 1)))
                break
            previous_le, previous = le, cumulative
    return result


result = dict(cell=cell, mode=mode, sink_rate=slow_rate, seconds=seconds, rps=RPS)
try:
    stack.start()
    stack.configure("mongo-redis")
    stack.compose("up", "--no-deps", "--force-recreate", "-d", "--wait", "--wait-timeout", "60", "app")
    stack.seed(rows)
    stack.calibrate_counters()
    stack.redis("FLUSHDB")
    stack.warm_all(rows)
    app = stack.compose("ps", "-q", "app")
    result["log_config"] = stack.run(["docker", "inspect", "--format", "{{json .HostConfig.LogConfig}}", app])
    result["image"] = stack.run(["docker", "inspect", "--format", "{{.Image}}", app])
    suite.workload(args, stack, fixture_file, output / "warmup", "warmup", 5)
    drain()
    counters, before, sink_before, cpu_before = stack.counters(), metrics(), sink_stats(), cpu()
    idle_before = [int(x) for x in Path("/proc/stat").read_text().split("\n")[0].split()[1:]]
    rate_file.write_text(str(slow_rate))
    thread = threading.Thread(target=sample)
    thread.start()
    try:
        began = time.monotonic()
        result["k6_exit"] = suite.workload(args, stack, fixture_file, output / "load", cell, seconds)
        result["load_wall_seconds"] = time.monotonic() - began
        cpu_after, sink_end = cpu(), sink_stats()
        idle_after = [int(x) for x in Path("/proc/stat").read_text().split("\n")[0].split()[1:]]
    finally:
        stop.set()
        thread.join()
    drain()
    after, sink_after, counters_after = metrics(), sink_stats(), stack.counters()
    ticks = [b - a for a, b in zip(idle_before, idle_after)]
    values = {k: v["values"] for k, v in json.loads((output / "load/summary.json").read_text())["metrics"].items()}
    result.update(
        client_success_ms=values.get("successful_redirect_duration"), client_all_ms=values.get("http_req_duration"),
        requests=values["http_reqs"]["count"], successful=values["successful_redirects"]["count"],
        transport_errors=values["transport_errors"]["count"], server_errors=values["server_error_redirects"]["count"],
        dropped=values.get("dropped_iterations", {}).get("count", 0),
        handler=handler(before, after),
        sink_bytes_during_load=sink_end["bytes"] - sink_before["bytes"],
        sink_bytes_total=sink_after["bytes"] - sink_before["bytes"],
        completion_lines=sink_after["completion_lines"] - sink_before["completion_lines"], warn_lines=sink_after["warn"],
        app_cpu_s=(cpu_after["usage_usec"] - cpu_before["usage_usec"]) / 1e6,
        throttled_s=(cpu_after["throttled_usec"] - cpu_before["throttled_usec"]) / 1e6,
        memory_peak=int(cgroup("memory.peak")), host_idle_pct=100 * ticks[3] / sum(ticks[:8]),
        redis_hits=counters_after["redis_hits"] - counters["redis_hits"],
        mongo_reads=counters_after["mongo_collection_reads"] - counters["mongo_collection_reads"] - 1,
        restarts=stack.run(["docker", "inspect", "--format", "{{.RestartCount}}", app]), samples=samples)
finally:
    rate_file.write_text("-1")
    try:
        stack.close()
        result["cleanup"] = "completed"
    finally:
        sink.kill()
        sink.wait()
        (output / "slow.json").write_text(json.dumps(result, indent=2) + "\n")
