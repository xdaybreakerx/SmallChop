#!/usr/bin/env python3
"""Summarise retrieved campaign evidence. Usage: analyze.py RESULTS_DIR OUTPUT_DIR"""
import gzip, json, re, sys
from pathlib import Path
from statistics import median

results, out = Path(sys.argv[1]), Path(sys.argv[2])
GC = re.compile(r"gc \d+ @[\d.]+s \d+%: .*? ms clock, ([\d.]+)\+([\d.]+)/([\d.]+)/([\d.]+)\+([\d.]+) ms cpu, (\d+)->(\d+)->(\d+) MB")
ROUTE = 'smallchop_http_requests_total{method="GET",route="/r/{code}",status_class="3xx"}'


def counter(path):
    for line in path.read_text().splitlines():
        if line.startswith(ROUTE):
            return float(line.split()[-1])
    return 0.0


points = []
for directory in sorted(p for p in results.iterdir() if p.is_dir()):
    seq, rev, rate, rep = directory.name.split("-")
    p = dict(name=directory.name, seq=int(seq), rev=rev, rate=int(rate[1:]), rep=int(rep[3:]), qualified=False, reasons=[])
    points.append(p)
    suite = json.loads((directory / "suite.json").read_text())
    p.update(revision=suite["source_revision"], dirty=suite["source_dirty"], cleanup=suite.get("cleanup"),
             app_image=suite.get("images_and_limits", {}).get("app", {}).get("image_id"))
    if not suite["measurements"]:
        p["reasons"] = [suite.get("error", "no measurement")]
        continue
    m = suite["measurements"][0]
    d = directory / m["directory"]
    summary = json.loads((d / "summary.json").read_text())["metrics"]
    run = json.loads((d / "run.json").read_text())
    host = json.loads((d / "host.json").read_text())
    n = m["requests"]
    ticks = [b - a for a, b in zip(host["before"]["proc_stat"], host["after"]["proc_stat"])]
    total = sum(ticks[:8])

    def cpu(name, field="usage_usec"):
        return host["after"][name][field] - host["before"][name][field]

    lat = m["latency_ms"]
    p.update(suite_qualified=m["qualified"], reasons=list(m["reasons"]), requests=n, rps=m["successful_rps"],
             p50=lat.get("med"), p95=lat.get("p(95)"), p99=lat.get("p(99)"), max=lat.get("max"),
             warm_drops=m["warmup_dropped_iterations"], drops=m["dropped_iterations"],
             errors=m["server_errors"] + m["rate_limited"] + m["transport_errors"],
             http_failed=summary.get("http_req_failed", {}).get("values", {}).get("passes", 0),
             redis_hits=m["backend_delta"]["redis_hits"], mongo_reads=m["backend_delta"]["mongo_reads"],
             idle_pct=100 * ticks[3] / total, steal_pct=100 * ticks[7] / total,
             k6_cores=sum(run["generator_cpu_seconds"].values()) / run["config"]["duration_seconds"],
             app_cpu_us_req=cpu("app") / n, app_cores=cpu("app") / 1e6 / run["config"]["duration_seconds"],
             app_throttled_s=cpu("app", "throttled_usec") / 1e6,
             redis_cpu_us_req=cpu("redis") / n, dockerd_cpu_us_req=cpu("docker_service") / n,
             containerd_cpu_us_req=cpu("containerd_service") / n,
             wchar_req=(host["app_io_after"]["wchar"] - host["app_io_before"]["wchar"]) / n,
             syscw_req=(host["app_io_after"]["syscw"] - host["app_io_before"]["syscw"]) / n)
    j = json.loads((directory / "judgement.json").read_text())
    p.update(qualified=j["qualified"], reasons=j["reasons"], log_config=j.get("log_config"), log_disk_bytes=host["log_disk_bytes"])
    start, end = host["start"][:26], host["end"][:26]
    lines = log_bytes = request_lines = gc = 0
    gc_cpu = alloc = 0.0
    live = None
    levels = {}
    with gzip.open(d / "app.log.gz", "rt", errors="replace") as f:
        for line in f:
            stamp, _, body = line.partition(" ")
            inside = start <= stamp[:26] <= end
            g = GC.match(body)
            if g:
                a, b, c, idle, e, heap, _, after = map(float, g.groups())
                if inside:
                    gc += 1
                    gc_cpu += a + b + c + e
                    if live is not None:
                        alloc += max(0, heap - live)
                live = after
            if inside:
                lines += 1
                log_bytes += len(body.encode())
                request_lines += '"http request completed"' in body and '"/r/{code}"' in body
                level = re.search(r'"level":"(WARN|ERROR)"', body)
                if level:
                    levels[level[1]] = levels.get(level[1], 0) + 1
    p.update(log_lines=lines, log_bytes=log_bytes, request_log_lines=request_lines, warn_error=levels,
             gc_cycles=gc, gc_cpu_ms=gc_cpu, approx_alloc_mb=alloc, approx_alloc_bytes_req=alloc * 1048576 / n)
    if (d / "metrics-after.prom").exists():
        p["metric_redirects"] = counter(d / "metrics-after.prom") - counter(d / "metrics-before.prom")

(out / "points.json").write_text(json.dumps(points, indent=2) + "\n")

FIELDS = ["rps", "p50", "p95", "p99", "app_cpu_us_req", "app_throttled_s", "redis_cpu_us_req", "dockerd_cpu_us_req",
          "containerd_cpu_us_req", "k6_cores", "idle_pct", "gc_cycles", "gc_cpu_ms", "approx_alloc_bytes_req",
          "log_bytes", "log_disk_bytes", "request_log_lines", "wchar_req", "syscw_req"]
groups = []
for rate in sorted({p["rate"] for p in points}):
    for rev in ("base", "cand"):
        runs = [p for p in points if p["rate"] == rate and p["rev"] == rev]
        good = [p for p in runs if p["qualified"]]
        g = dict(rate=rate, rev=rev, qualified=len(good), total=len(runs),
                 first3_qualified=sum(p["qualified"] for p in runs if p["rep"] <= 3))
        for field in FIELDS:
            values = [p[field] for p in good if p.get(field) is not None]
            if values:
                g[field] = dict(median=median(values), min=min(values), max=max(values))
        groups.append(g)
(out / "groups.json").write_text(json.dumps(groups, indent=2) + "\n")

table = ["| Run | Q | RPS | p50 | p95 | p99 | drops warm/meas | errors | idle % | k6 cores | app µs/req | GC | reasons |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
for p in points:
    if "p95" not in p:
        table.append(f"| {p['name']} | no |||||||||||{'; '.join(p['reasons'])} |")
        continue
    table.append(f"| {p['name']} | {'yes' if p['qualified'] else 'NO'} | {p['rps']:.0f} | {p['p50']:.3f} | {p['p95']:.3f} | {p['p99']:.3f} | "
                 f"{p['warm_drops']}/{p['drops']} | {p['errors']} | {p['idle_pct']:.0f} | {p['k6_cores']:.2f} | {p['app_cpu_us_req']:.1f} | {p['gc_cycles']} | {'; '.join(p['reasons'])} |")
(out / "points.md").write_text("\n".join(table) + "\n")
print("\n".join(table))
for g in groups:
    print(g["rate"], g["rev"], f"{g['qualified']}/{g['total']}", {k: round(v["median"], 3) for k, v in g.items() if isinstance(v, dict)})
print("provenance", {(p["rev"], p["revision"], p["dirty"], p["app_image"], p["cleanup"]) for p in points})
print("metric mismatches", [p["name"] for p in points if p["rev"] == "cand" and "requests" in p and p.get("metric_redirects") != p["requests"]])
print("warn/error", {p["name"]: p["warn_error"] for p in points if p.get("warn_error")})

verdict = []
G = {(g["rate"], g["rev"]): g for g in groups}
for rate in sorted({p["rate"] for p in points}):
    b, c = G[rate, "base"], G[rate, "cand"]
    v = dict(rate=rate, qualified=[b["qualified"], c["qualified"]], flags=[])
    if c["first3_qualified"] < b["first3_qualified"]:
        v["flags"].append("reliability")
    if min(b["qualified"], c["qualified"]) >= 3:
        for f, rel, absolute in (("p95", .10, .10), ("p99", .20, .25), ("app_cpu_us_req", .15, 0), ("rps", -.005, 0)):
            x, y = b[f]["median"], c[f]["median"]
            v[f] = [x, y]
            if (y < x * (1 + rel)) if f == "rps" else (y > x * (1 + rel) and y - x > absolute):
                v["flags"].append(f)
    else:
        v["flags"].append("not qualified")
    verdict.append(v)
(out / "verdict.json").write_text(json.dumps(verdict, indent=2) + "\n")
for v in verdict:
    print("verdict", v)
