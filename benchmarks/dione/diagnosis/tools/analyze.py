#!/usr/bin/env python3
"""Summarise evidence on the host or locally. Usage: analyze.py ROOT OUTPUT_DIR"""
import json, re, sys
from pathlib import Path
from statistics import median

root, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(exist_ok=True)


def handler_stats(d):
    def read(name):
        buckets, total, count = {}, 0.0, 0.0
        for line in (d / name).read_text().splitlines():
            if 'route="/r/{code}"' not in line or not line.startswith("smallchop_http_request_duration"):
                continue
            value = float(line.split()[-1])
            if "_bucket{" in line:
                le = float(re.search(r'le="([^"]+)"', line)[1])
                buckets[le] = value
            elif "_sum{" in line:
                total = value
            else:
                count = value
        return buckets, total, count
    if not (d / "metrics-after.prom").exists():
        return None, None
    (b0, s0, c0), (b1, s1, c1) = read("metrics-before.prom"), read("metrics-after.prom")
    n = c1 - c0
    if not n:
        return None, None
    prev_le, prev = 0.0, 0.0
    p99 = None
    for le in sorted(b1):
        cumulative = b1[le] - b0.get(le, 0)
        if cumulative >= .99 * n:
            p99 = 1000 * (prev_le + (le - prev_le) * (.99 * n - prev) / max(cumulative - prev, 1))
            break
        prev_le, prev = le, cumulative
    return 1000 * (s1 - s0) / n, p99


points = []
for directory in sorted(p for p in (root / "results").iterdir() if p.is_dir()):
    seq, config, rate, rep = directory.name.split(".")
    j = json.loads((directory / "judgement.json").read_text())
    p = dict(name=directory.name, config=config, rate=int(rate[1:]), rep=int(rep[3:]), **j)
    points.append(p)
    suite = json.loads((directory / "suite.json").read_text())
    p.update(revision=suite["source_revision"], dirty=suite["source_dirty"], cleanup=suite.get("cleanup"),
             image=suite.get("images_and_limits", {}).get("app", {}).get("image_id"))
    if not suite["measurements"]:
        continue
    m = suite["measurements"][0]
    d = directory / m["directory"]
    run, host = json.loads((d / "run.json").read_text()), json.loads((d / "host.json").read_text())
    stats = json.loads((d / "logstats.json").read_text())
    n = m["requests"]
    ticks = [b - a for a, b in zip(host["before"]["proc_stat"], host["after"]["proc_stat"])]
    total = sum(ticks[:8])

    def cpu(name, field="usage_usec"):
        return host["after"][name][field] - host["before"][name][field]

    def io(field):
        return (host["app_io_after"][field] - host["app_io_before"][field]) / n

    mean, p99 = handler_stats(d)
    lat = m["latency_ms"]
    p.update(requests=n, rps=m["successful_rps"], p50=lat.get("med"), p95=lat.get("p(95)"), p99=lat.get("p(99)"), max=lat.get("max"),
             drops=m["dropped_iterations"], warm_drops=m["warmup_dropped_iterations"],
             errors=m["server_errors"] + m["rate_limited"] + m["transport_errors"],
             redis_hits=m["backend_delta"]["redis_hits"], mongo_reads=m["backend_delta"]["mongo_reads"],
             idle_pct=100 * ticks[3] / total, k6_cores=sum(run["generator_cpu_seconds"].values()) / run["config"]["duration_seconds"],
             app_cpu_us_req=cpu("app") / n, throttled_s=cpu("app", "throttled_usec") / 1e6,
             dockerd_us_req=cpu("docker_service") / n, containerd_us_req=cpu("containerd_service") / n,
             redis_us_req=cpu("redis") / n, wchar_req=io("wchar"), syscw_req=io("syscw"),
             gc_cycles=stats["gc_cycles"], gc_cpu_ms=stats["gc_cpu_ms"], retained_completion_lines=stats["request_log_lines"],
             warn_error=stats["warn"] + stats["error"], log_disk_mb=host["log_disk_bytes"] / 1e6, handler_mean_ms=mean, handler_p99_ms=p99)

FIELDS = ["rps", "p50", "p95", "p99", "app_cpu_us_req", "throttled_s", "dockerd_us_req", "containerd_us_req", "redis_us_req", "wchar_req",
          "syscw_req", "gc_cycles", "gc_cpu_ms", "retained_completion_lines", "log_disk_mb", "handler_mean_ms", "handler_p99_ms", "k6_cores", "idle_pct"]
ORDER = ["base", "noid", "idonly", "nolog", "discard", "cand", "sample", "cand-rot", "cand-nb"]
groups = []
for rate in sorted({p["rate"] for p in points}):
    for config in ORDER:
        runs = [p for p in points if (p["rate"], p["config"]) == (rate, config)]
        good = [p for p in runs if p["qualified"]]
        g = dict(rate=rate, config=config, qualified=len(good), total=len(runs))
        for f in FIELDS:
            v = [p[f] for p in good if p.get(f) is not None]
            if v:
                g[f] = dict(median=median(v), min=min(v), max=max(v))
        groups.append(g)

slow = []
if (root / "slow").exists():
    for directory in sorted(p for p in (root / "slow").iterdir() if p.is_dir() and not p.name.startswith("00.")):
        r = json.loads((directory / "slow.json").read_text())
        samples = r.pop("samples", [])
        r["name"] = directory.name
        r["peak_goroutines"] = max((s.get("goroutines", 0) for s in samples), default=None)
        r["peak_blocked_in_log"] = max((sum(s.get("blocked", {}).values()) for s in samples), default=None)
        r["peak_rss_mb"] = max((s.get("VmRSS", 0) for s in samples), default=0) / 1024
        r["peak_threads"] = max((s.get("Threads", 0) for s in samples), default=None)
        r["livez_failed"] = f"{sum(not s['livez_ok'] for s in samples)}/{len(samples)}"
        r["samples"] = samples
        slow.append(r)
(out / "points.json").write_text(json.dumps(points, indent=1) + "\n")
(out / "groups.json").write_text(json.dumps(groups, indent=1) + "\n")
(out / "slow.json").write_text(json.dumps(slow, indent=1) + "\n")


def fmt(v, digits=3):
    return "-" if v is None else f"{v:.{digits}f}" if isinstance(v, float) else str(v)


lines = ["## Part A medians (qualified runs)", "",
         "| RPS | config | q | p50 | p95 | p99 | app µs/req | throttled s | dockerd µs/req | containerd µs/req | app write B/req | GC | GC ms | handler p99 | retained lines |",
         "|" + "---|" * 15]
for g in groups:
    def m(f, d=3):
        return fmt(float(g[f]["median"]), d) if f in g else "-"
    lines.append(f"| {g['rate']} | {g['config']} | {g['qualified']}/{g['total']} | {m('p50')} | {m('p95')} | {m('p99')} | {m('app_cpu_us_req',1)} | "
                 f"{m('throttled_s',2)} | {m('dockerd_us_req',1)} | {m('containerd_us_req',1)} | {m('wchar_req',0)} | {m('gc_cycles',0)} | {m('gc_cpu_ms',0)} | {m('handler_p99_ms')} | {m('retained_completion_lines',0)} |")
lines += ["", "## Part A all points", "", "| run | q | rps | p50 | p95 | p99 | drops | errors | app µs/req | idle % | reasons |", "|" + "---|" * 11]
for p in points:
    lines.append(f"| {p['name']} | {'yes' if p['qualified'] else 'NO'} | {fmt(p.get('rps'),0)} | {fmt(p.get('p50'))} | {fmt(p.get('p95'))} | {fmt(p.get('p99'))} | "
                 f"{p.get('drops')} | {p.get('errors')} | {fmt(p.get('app_cpu_us_req'),1)} | {fmt(p.get('idle_pct'),0)} | {'; '.join(p['reasons'])} |")
lines += ["", "## Part B all points", "",
          "| run | ok/req | errors | drops | client ok p50/p95/p99 | client all p95/p99/max | handler mean/p99 | sink B (load) | lines/handled | goroutines | blocked in log | RSS MB | livez fail | app CPU s | throttled s | redis hits | mongo |",
          "|" + "---|" * 17]
for r in slow:
    ok, al, h = r.get("client_success_ms") or {}, r.get("client_all_ms") or {}, r.get("handler", {})
    lines.append(f"| {r['name']} | {r.get('successful')}/{r.get('requests')} | {r.get('transport_errors', 0) + r.get('server_errors', 0)} | {r.get('dropped')} | "
                 f"{fmt(ok.get('med'),2)}/{fmt(ok.get('p(95)'),2)}/{fmt(ok.get('p(99)'),2)} | {fmt(al.get('p(95)'),1)}/{fmt(al.get('p(99)'),1)}/{fmt(al.get('max'),1)} | "
                 f"{fmt(h.get('mean_ms'))}/{fmt(h.get('p99_ms'))} | {r.get('sink_bytes_during_load')} | {r.get('completion_lines')}/{h.get('count', 0):.0f} | {r['peak_goroutines']} | "
                 f"{r['peak_blocked_in_log']} | {r['peak_rss_mb']:.0f} | {r['livez_failed']} | {fmt(r.get('app_cpu_s'),1)} | {fmt(r.get('throttled_s'),2)} | {r.get('redis_hits')} | {r.get('mongo_reads')} |")
(out / "tables.md").write_text("\n".join(lines) + "\n")
print("\n".join(lines))
