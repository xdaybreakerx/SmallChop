#!/usr/bin/env python3
"""Ladder steps and #38 thresholds. Usage: attribution.py SUMMARY_DIR"""
import json, sys
from pathlib import Path
from statistics import median
d = Path(sys.argv[1])
points = [p for p in json.loads((d / "points.json").read_text()) if p["qualified"]]
F = ["app_cpu_us_req", "p50", "p95", "p99", "throttled_s", "dockerd_us_req", "containerd_us_req", "gc_cpu_ms"]
STEPS = [("residual", "base", "noid"), ("request ID", "noid", "idonly"), ("metrics", "idonly", "nolog"), ("JSON encode", "nolog", "discard"),
         ("write + Docker", "discard", "cand"), ("completion log total", "nolog", "cand"), ("total", "base", "cand"), ("sample vs cand", "cand", "sample"),
         ("rotation vs cand", "cand", "cand-rot"), ("non-blocking vs cand", "cand", "cand-nb")]
out = ["## Steps: difference of medians; * = per-run ranges do not overlap"]
for rate in (8000, 11000):
    def vals(c, f):
        return {p["rep"]: p[f] for p in points if p["rate"] == rate and p["config"] == c}
    out += ["", f"### {rate} RPS", "| step | " + " | ".join(F) + " |", "|" + "---|" * (len(F) + 1)]
    for name, a, b in STEPS:
        cells = []
        for f in F:
            x, y = vals(a, f).values(), vals(b, f).values()
            star = "*" if min(y) > max(x) or max(y) < min(x) else ""
            cells.append(f"{median(y) - median(x):+.3f}{star}")
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    out += ["", "Paired same-repetition app CPU µs/request differences (median [min, max]):"]
    for name, a, b in STEPS:
        x, y = vals(a, "app_cpu_us_req"), vals(b, "app_cpu_us_req")
        diff = [y[r] - x[r] for r in x if r in y]
        out.append(f"- {name}: {median(diff):+.1f} [{min(diff):+.1f}, {max(diff):+.1f}], n={len(diff)}")
    out += ["", "#38 thresholds against base:"]
    for c in ["noid", "idonly", "nolog", "discard", "cand", "sample", "cand-rot", "cand-nb"]:
        flags = []
        for f, rel, absolute in (("p95", .10, .10), ("p99", .20, .25), ("app_cpu_us_req", .15, 0)):
            x, y = median(vals("base", f).values()), median(vals(c, f).values())
            if y - x > absolute and y / x - 1 > rel:
                flags.append(f"{f} +{100 * (y / x - 1):.0f}%")
        out.append(f"- {c}: {', '.join(flags) or 'within thresholds'}")
print("\n".join(out))
