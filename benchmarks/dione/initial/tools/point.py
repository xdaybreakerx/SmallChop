#!/usr/bin/env python3
"""Run the unmodified suite.py of one checkout, adding gctrace and host/cgroup snapshots around measurement."""
import json, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
checkout = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(checkout / "benchmarks"))
import suite  # noqa: E402

configure, workload = suite.Stack.configure, suite.workload


def patched_configure(self, mode):
    configure(self, mode)
    with self.env_file.open("a") as f:
        f.write("GODEBUG=gctrace=1\n")


def kv(path):
    return {a: int(b) for a, b in (line.replace(":", "").split()[:2] for line in Path(path).read_text().splitlines())}


def snapshot(containers):
    cg = Path("/sys/fs/cgroup/system.slice")
    result = {name: kv(cg / f"docker-{cid}.scope" / "cpu.stat") for name, cid in zip(("app", "mongo", "redis"), containers)}
    for service in ("docker", "containerd"):
        result[service + "_service"] = kv(cg / f"{service}.service" / "cpu.stat")
    result["proc_stat"] = [int(x) for x in Path("/proc/stat").read_text().split("\n")[0].split()[1:]]
    result["sda"] = next(l.split()[3:] for l in Path("/proc/diskstats").read_text().splitlines() if l.split()[2] == "sda")
    result["loadavg"] = Path("/proc/loadavg").read_text().strip()
    return result


def app_io(stack, cid):
    raw = stack.run(["docker", "exec", cid, "cat", "/proc/1/io"], record=False)
    return {a: int(b) for a, b in (line.split(": ") for line in raw.splitlines())}


def metrics(stack, cid):
    r = subprocess.run(["docker", "exec", cid, "wget", "-qO-", "http://127.0.0.1:9090/metrics"],
                       capture_output=True, text=True, timeout=20)
    return r.stdout if r.returncode == 0 else None


def patched_workload(args, stack, fixture_file, directory, label, duration, containers=None):
    if label.endswith("-warmup"):
        return workload(args, stack, fixture_file, directory, label, duration, containers)
    app = containers[0]
    before_metrics = metrics(stack, app)
    io_before = app_io(stack, app)
    before = snapshot(containers)
    start, mono = datetime.now(timezone.utc).isoformat(), time.monotonic()
    code = workload(args, stack, fixture_file, directory, label, duration, containers)
    wall, end = time.monotonic() - mono, datetime.now(timezone.utc).isoformat()
    after = snapshot(containers)
    io_after = app_io(stack, app)
    after_metrics = metrics(stack, app)
    (directory / "host.json").write_text(json.dumps(dict(start=start, end=end, wall_seconds=wall,
        before=before, after=after, app_io_before=io_before, app_io_after=io_after), indent=2) + "\n")
    if after_metrics is not None:
        (directory / "metrics-before.prom").write_text(before_metrics or "")
        (directory / "metrics-after.prom").write_text(after_metrics)
    return code


suite.Stack.configure, suite.workload = patched_configure, patched_workload
sys.argv = [str(checkout / "benchmarks/suite.py")] + sys.argv[2:]
try:
    sys.exit(suite.main())
except (Exception, KeyboardInterrupt) as error:
    print(f"point: {error!r}", file=sys.stderr)
    sys.exit(2)
