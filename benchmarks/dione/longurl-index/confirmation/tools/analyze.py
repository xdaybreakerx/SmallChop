#!/usr/bin/env python3
"""Recompute every table and the four declared decision criteria from points.csv and raw files.
Usage: analyze.py RUN_DIR > RESULTS.md      (stdlib only)"""
import csv, json, math, statistics, sys
from pathlib import Path

run = Path(sys.argv[1])
rows = list(csv.DictReader((run / "points.csv").open()))
for r in rows:
    for k in ("repetition", "N", "requests", "ok_200", "status_503", "other", "dropped"):
        r[k] = int(r[k]) if r[k] != "" else None
    for k in ("p50_ms", "p95_ms", "p99_ms", "max_ms", "mongo_cpu", "app_cpu", "redis_cpu", "host_idle", "explain_ms",
              "scanned_objects_delta", "docs_examined_absent", "docs_examined_last", "mongo_cpu_max", "app_cpu_max", "redis_cpu_max", "drain_s"):
        r[k] = float(r[k]) if r.get(k, "") != "" else None
    r["valid"] = r["valid"] == "True"


def pct(v, q):
    v = sorted(v)
    k = (len(v) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def raw_c1(r):
    f = run / "cells" / r["cell_id"] / "c1-latencies.csv"
    lat = []
    st = {}
    for x in csv.DictReader(f.open()):
        lat.append(float(x["latency_ms"]))
        st[x["status"]] = st.get(x["status"], 0) + 1
    return lat, st


# ---- recompute C1 stats from raw and cross-check the CSV
mismatch = []
for r in rows:
    if r["part"] == "C1":
        lat, st = raw_c1(r)
        r["raw_p50"], r["raw_p95"], r["raw_p99"] = pct(lat, 50), pct(lat, 95), pct(lat, 99)
        r["raw_n"], r["raw_ok"] = len(lat), st.get("200", 0)
        if abs(r["raw_p50"] - r["p50_ms"]) > 0.01 or r["raw_n"] != r["requests"]:
            mismatch.append(r["cell_id"])
        ex = json.loads((run / "cells" / r["cell_id"] / "explain.json").read_text())
        r["ex"] = ex
        r["raw_docs_absent"], r["raw_docs_last"] = ex["absent"]["docs"], ex["last"]["docs"]
        r["raw_chain_absent"], r["raw_chain_last"] = ex["absent"]["chain"], ex["last"]["chain"]

out = []
P = out.append
sizes = sorted({r["N"] for r in rows})
reps = sorted({r["repetition"] for r in rows})
ARMS = ["none", "index"]


def sel(part, arm, n=None, valid_only=True, rep=None):
    return [r for r in rows if r["part"] == part and r["arm"] == arm and (n is None or r["N"] == n)
            and (rep is None or r["repetition"] == rep) and (r["valid"] or not valid_only)]


def med_range(vals, fmt="{:.1f}"):
    vals = [v for v in vals if v is not None]
    if not vals:
        return "n/a"
    return f"{fmt.format(statistics.median(vals))} ({fmt.format(min(vals))}–{fmt.format(max(vals))})"


def per_rep(rs, key, fmt="{:.1f}"):
    d = {r["repetition"]: r[key] for r in rs}
    return " / ".join(f"r{k}={fmt.format(d[k])}" if d[k] is not None else f"r{k}=n/a" for k in sorted(d))


P(f"# Results: {run.name}\n")
P(f"points.csv rows: {len(rows)}; valid: {sum(r['valid'] for r in rows)}; invalid: {sum(not r['valid'] for r in rows)}")
P(f"C1 CSV-vs-raw recomputation mismatches: {mismatch or 'none'}\n")

# ---- environment
envf = run / "environment.json"
if envf.exists():
    e = json.loads(envf.read_text())
    P("## Environment\n")
    P("```json\n" + json.dumps({k: v for k, v in e.items() if k != "args"}, indent=1) + "\n```\n")
    P("Campaign args: `" + json.dumps(e.get("args")) + "`\n")

# ---- Part A
P("## Part A: index inventory (empty database, one link created over HTTP)\n")
a_ok = []
for f in sorted(run.glob("partA-indexes-rep*.json")):
    j = json.loads(f.read_text())
    keys = [ix["key"] for ix in j["indexes"]["urls"]]
    has = any("longURL" in k for k in keys)
    a_ok.append(not has and j["http_status"] == 200)
    P(f"- {f.name}: HTTP {j['http_status']}; `urls` indexes {json.dumps(j['indexes']['urls'])}; `counters` indexes {json.dumps(j['indexes']['counters'])}; longURL index present: {has}")
P("")

# ---- Criteria
def evalcrit(valid_only):
    c = {}
    c[1] = (bool(a_ok) and len(a_ok) == len(reps) and all(a_ok), f"{len(a_ok)} inventories, all without longURL index" if all(a_ok) else "index present or missing inventory")
    # 2
    miss, bad = [], []
    for rep in reps:
        for n in sizes:
            rs = sel("C1", "none", n, valid_only, rep)
            if not rs:
                miss.append((rep, n)); continue
            r = rs[0]
            if not ("COLLSCAN" in r["raw_chain_absent"] and r["raw_docs_absent"] == n):
                bad.append((rep, n, r["raw_chain_absent"], r["raw_docs_absent"]))
    c[2] = (not miss and not bad, f"missing {miss} bad {bad}" if (miss or bad) else f"COLLSCAN with docsExamined=N at all {len(sizes)} sizes x {len(reps)} reps")
    # 3
    parts, ok3 = [], True
    n_lo, n_hi = 1000, 100000
    for rep in reps:
        a, b = sel("C1", "none", n_lo, valid_only, rep), sel("C1", "none", n_hi, valid_only, rep)
        if not a or not b:
            parts.append(f"r{rep}: missing"); ok3 = False; continue
        ratio = b[0]["raw_p50"] / a[0]["raw_p50"]
        parts.append(f"r{rep}: {b[0]['raw_p50']:.3f}/{a[0]['raw_p50']:.3f} = {ratio:.2f}x")
        ok3 &= ratio >= 5
    c[3] = (ok3, "; ".join(parts))
    # 4
    parts, ok4 = [], True
    for rep in reps:
        for n in sizes:
            rs = sel("C1", "index", n, valid_only, rep)
            if not rs:
                parts.append(f"r{rep} N={n}: missing"); ok4 = False; continue
            r = rs[0]
            if r["raw_docs_absent"] > 1 or r["raw_docs_last"] > 1:
                ok4 = False; parts.append(f"r{rep} N={n}: docs {r['raw_docs_absent']}/{r['raw_docs_last']}")
        a, b = sel("C1", "index", 1000, valid_only, rep), sel("C1", "index", 1000000, valid_only, rep)
        if not a or not b:
            parts.append(f"r{rep}: p50 ratio missing"); ok4 = False; continue
        ratio = b[0]["raw_p50"] / a[0]["raw_p50"]
        parts.append(f"r{rep}: index p50 1M/1k = {b[0]['raw_p50']:.3f}/{a[0]['raw_p50']:.3f} = {ratio:.2f}x")
        ok4 &= ratio <= 2
    c[4] = (ok4, "; ".join(parts))
    return c


for label, vo in (("valid cells only (declared)", True), ("sensitivity: all cells including invalid", False)):
    c = evalcrit(vo)
    P(f"## Decision criteria: {label}\n")
    names = {1: "Part A shows no longURL index", 2: "none arm: COLLSCAN, docsExamined = N at every N",
             3: "none C1 p50 at N=100k >= 5x that at N=1k, every rep",
             4: "index arm examines <=1 doc AND index C1 p50 at 1M <= 2x that at 1k, every rep"}
    for k in (1, 2, 3, 4):
        P(f"- Criterion {k} ({names[k]}): **{'HOLDS' if c[k][0] else 'FAILS'}** — {c[k][1]}")
    if all(c[k][0] for k in c):
        v = "CONFIRMED"
    elif all(c[k][0] for k in (1, 2, 3)):
        v = "CONFIRMED SCAN, CAUSE OF LATENCY NOT ISOLATED (criterion 4 fails)"
    else:
        v = "NOT CONFIRMED"
    P(f"\n**Verdict ({label}): {v}**\n")

# ---- invalid cells
P("## Invalid cells\n")
inv = [r for r in rows if not r["valid"]]
if not inv:
    P("None.\n")
for r in inv:
    P(f"- rep{r['repetition']} N={r['N']} {r['arm']} {r['part']} ({r['cell_id']}): {r['reason']}")
P("")

# ---- C1 table
P("## C1: unloaded sequential creates (latency ms, per-request raw; median of repetitions and (min–max))\n")
P("| N | arm | reps | requests (per rep) | p50 | p95 | p99 | 503s | scannedObjects delta | explain absent: stage / docs / ms | explain last: docs | mongo CPU% | app CPU% | per-rep p50 |")
P("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for n in sizes:
    for arm in ARMS:
        rs = sel("C1", arm, n)
        if not rs:
            continue
        P(f"| {n:,} | {arm} | {len(rs)} | {per_rep(rs,'requests','{:.0f}')} | {med_range([r['raw_p50'] for r in rs],'{:.2f}')} | {med_range([r['raw_p95'] for r in rs],'{:.2f}')} | "
          f"{med_range([r['raw_p99'] for r in rs],'{:.2f}')} | {sum(r['status_503'] for r in rs)} | {med_range([r['scanned_objects_delta'] for r in rs],'{:.0f}')} | "
          f"{rs[0]['raw_chain_absent']} / {med_range([r['raw_docs_absent'] for r in rs],'{:.0f}')} / {med_range([r['ex']['absent']['ms'] for r in rs],'{:.0f}')} | "
          f"{med_range([r['raw_docs_last'] for r in rs],'{:.0f}')} | {med_range([r['mongo_cpu'] for r in rs],'{:.0f}')} | {med_range([r['app_cpu'] for r in rs],'{:.0f}')} | {per_rep(rs,'raw_p50','{:.2f}')} |")
P("")

# ---- C2 table
P("## C2: offered load 10 creates/s for 30 s (k6 constant arrival; latency ms over ALL responses incl. 503)\n")
P("| N | arm | reps | requests | ok_200 | 503 | other | dropped | p50 | p95 | p99 | max | mongo CPU% | app CPU% | host idle% |")
P("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for n in sizes:
    for arm in ARMS:
        rs = sel("C2", arm, n)
        if not rs:
            continue
        P(f"| {n:,} | {arm} | {len(rs)} | {med_range([r['requests'] for r in rs],'{:.0f}')} | {med_range([r['ok_200'] for r in rs],'{:.0f}')} | {med_range([r['status_503'] for r in rs],'{:.0f}')} | "
          f"{med_range([r['other'] for r in rs],'{:.0f}')} | {med_range([r['dropped'] for r in rs],'{:.0f}')} | {med_range([r['p50_ms'] for r in rs],'{:.1f}')} | {med_range([r['p95_ms'] for r in rs],'{:.1f}')} | "
          f"{med_range([r['p99_ms'] for r in rs],'{:.1f}')} | {med_range([r['max_ms'] for r in rs],'{:.0f}')} | {med_range([r['mongo_cpu'] for r in rs],'{:.0f}')} | {med_range([r['app_cpu'] for r in rs],'{:.0f}')} | {med_range([r['host_idle'] for r in rs],'{:.0f}')} |")
P("\nPer-repetition C2 p50 / 503 / dropped:\n")
for n in sizes:
    for arm in ARMS:
        rs = sel("C2", arm, n)
        if rs:
            P(f"- N={n:,} {arm}: p50 {per_rep(rs,'p50_ms','{:.1f}')}; 503 {per_rep(rs,'status_503','{:.0f}')}; dropped {per_rep(rs,'dropped','{:.0f}')}")
P("")

# ---- smallest N with any 503
P("## Secondary: smallest tested N with any 503 (C1 or C2, any valid repetition)\n")
for arm in ARMS:
    hit = [n for n in sizes if any(r["status_503"] for p in ("C1", "C2") for r in sel(p, arm, n))]
    P(f"- {arm}: {min(hit):,}" if hit else f"- {arm}: none in tested sizes")
P("")

# ---- D table
P("## D: interference at N = 1,000,000 (cache disabled; 500 redirects/s over 1,000 known links, with 0 and 10 creates/s)\n")
dparts = sorted({r["part"] for r in rows if r["part"].startswith("D")})
if dparts:
    P("(ok_200 for redirect rows counts valid 308 responses.)\n")
    P("| arm | part | reps | requests | ok | 503 | other | dropped | p50 | p95 | p99 | max | mongo CPU% | app CPU% | redis CPU% | host idle% |")
    P("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for part in dparts:
        for arm in ARMS:
            rs = [r for r in rows if r["part"] == part and r["arm"] == arm and r["valid"]]
            if not rs:
                continue
            P(f"| {arm} | {part} | {len(rs)} | {med_range([r['requests'] for r in rs],'{:.0f}')} | {med_range([r['ok_200'] for r in rs],'{:.0f}')} | {med_range([r['status_503'] for r in rs],'{:.0f}')} | "
              f"{med_range([r['other'] for r in rs],'{:.0f}')} | {med_range([r['dropped'] for r in rs],'{:.0f}')} | {med_range([r['p50_ms'] for r in rs],'{:.1f}')} | {med_range([r['p95_ms'] for r in rs],'{:.1f}')} | "
              f"{med_range([r['p99_ms'] for r in rs],'{:.1f}')} | {med_range([r['max_ms'] for r in rs],'{:.0f}')} | {med_range([r['mongo_cpu'] for r in rs],'{:.0f}')} | {med_range([r['app_cpu'] for r in rs],'{:.0f}')} | {med_range([r['redis_cpu'] for r in rs],'{:.0f}')} | {med_range([r['host_idle'] for r in rs],'{:.0f}')} |")
    P("\nPer-repetition D values (p50 / p99 / 503):\n")
    for part in dparts:
        for arm in ARMS:
            rs = [r for r in rows if r["part"] == part and r["arm"] == arm]
            if rs:
                P(f"- {arm} {part}: p50 {per_rep(rs,'p50_ms')}; p99 {per_rep(rs,'p99_ms')}; 503 {per_rep(rs,'status_503','{:.0f}')}; valid {[r['valid'] for r in sorted(rs,key=lambda x:x['repetition'])]}")
    P("\nDifferences (median of repetitions, redirect p99 ms): ")
    def m(part, arm, key="p99_ms"):
        v = [r[key] for r in rows if r["part"] == part and r["arm"] == arm and r["valid"] and r[key] is not None]
        return statistics.median(v) if v else None
    for arm in ARMS:
        a, b = m("D0-redirect", arm), m("D10-redirect", arm)
        if a is not None and b is not None:
            P(f"- {arm}: redirect p99 with 0 creates {a:.1f} -> with 10 creates/s {b:.1f}")
    for part in ("D0-redirect", "D10-redirect"):
        a, b = m(part, "none"), m(part, "index")
        if a is not None and b is not None:
            P(f"- {part}: redirect p99 none {a:.1f} vs index {b:.1f}")
    P("")

# ---- per-cell resource / quiesce info
P("## Per-cell drain time (seconds waiting for abandoned Mongo operations after load) — cells > 1 s\n")
for r in rows:
    if r["drain_s"] and r["drain_s"] > 1 and r["part"] in ("C1", "C2", "D0-redirect", "D10-redirect"):
        P(f"- {r['cell_id']} {r['part']}: {r['drain_s']} s")
P("")
print("\n".join(out))
