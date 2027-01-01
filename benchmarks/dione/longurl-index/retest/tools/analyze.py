#!/usr/bin/env python3
"""Recompute every table and the five declared retest criteria (per repetition) from raw files.
Usage: analyze.py RUN_DIR [PARTE_DIR] > RESULTS-RETEST.md      (stdlib only)
RUN_DIR holds points.csv, cells/, partA-indexes-rep*-*.json, images.jsonl, environment.json.
PARTE_DIR (optional) holds E-rep*/ raw files."""
import csv, json, math, re, statistics, sys
from datetime import datetime, timezone
from pathlib import Path

run = Path(sys.argv[1])
parte = Path(sys.argv[2]) if len(sys.argv) > 2 else None
rows = list(csv.DictReader((run / "points.csv").open()))
INTS = ("repetition", "N", "requests", "ok_200", "status_503", "other", "dropped")
FLOATS = ("p50_ms", "p95_ms", "p99_ms", "max_ms", "mongo_cpu", "app_cpu", "redis_cpu", "host_idle", "explain_ms",
          "scanned_objects_delta", "docs_examined_absent", "docs_examined_last", "mongo_cpu_max", "app_cpu_max", "redis_cpu_max", "drain_s")
for r in rows:
    for k in INTS:
        r[k] = int(r[k]) if r[k] != "" else None
    for k in FLOATS:
        r[k] = float(r[k]) if r.get(k, "") != "" else None
    r["valid"] = r["valid"] == "True"


def pct(v, q):
    v = sorted(v)
    k = (len(v) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


mismatch = []
for r in rows:
    cd = run / "cells" / r["cell_id"]
    if r["part"] == "C1":
        lat, st = [], {}
        for x in csv.DictReader((cd / "c1-latencies.csv").open()):
            lat.append(float(x["latency_ms"])); st[x["status"]] = st.get(x["status"], 0) + 1
        r["p50"], r["p95"], r["p99"] = pct(lat, 50), pct(lat, 95), pct(lat, 99)
        if abs(r["p50"] - r["p50_ms"]) > 0.01 or len(lat) != r["requests"]:
            mismatch.append(r["cell_id"])
        ex = json.loads((cd / "explain.json").read_text())
        r["ex"] = ex
        r["docs_absent"], r["docs_last"] = ex["absent"]["docs"], ex["last"]["docs"]
        r["chain_absent"], r["chain_last"] = ex["absent"]["chain"], ex["last"]["chain"]
    else:
        sc = "create" if r["part"] in ("C2", "D10-create") else "redirect"
        s = json.loads((cd / "k6-summary.json").read_text())["metrics"]
        g = lambda name, key: s.get(name, {}).get("values", {}).get(key)
        r["p50"], r["p95"], r["p99"] = g(f"{sc}_lat", "med"), g(f"{sc}_lat", "p(95)"), g(f"{sc}_lat", "p(99)")
        if r["p99"] is None or abs(r["p99"] - r["p99_ms"]) > 0.01 or int(g(f"{sc}_n", "count")) != r["requests"]:
            mismatch.append(r["cell_id"] + "/" + sc)

out = []
P = out.append
sizes = sorted({r["N"] for r in rows})
reps = sorted({r["repetition"] for r in rows})
ARMS = ["base", "fix"]


def sel(part, arm, n=None, valid_only=True, rep=None):
    return [r for r in rows if r["part"] == part and r["arm"] == arm and (n is None or r["N"] == n)
            and (rep is None or r["repetition"] == rep) and (r["valid"] or not valid_only)]


def med_range(vals, fmt="{:.2f}"):
    vals = [v for v in vals if v is not None]
    if not vals:
        return "n/a"
    return f"{fmt.format(statistics.median(vals))} ({fmt.format(min(vals))}–{fmt.format(max(vals))})"


def per_rep(rs, key, fmt="{:.2f}"):
    d = {r["repetition"]: r[key] for r in rs}
    return " / ".join(f"r{k}={fmt.format(d[k])}" if d[k] is not None else f"r{k}=n/a" for k in sorted(d))


P(f"# Retest results: {run.name}\n")
P(f"points.csv rows: {len(rows)}; valid: {sum(r['valid'] for r in rows)}; invalid: {sum(not r['valid'] for r in rows)}")
P(f"CSV-vs-raw recomputation mismatches (C1 raw latencies, C2/D k6 summaries): {mismatch or 'none'}\n")

envf = run / "environment.json"
if envf.exists():
    e = json.loads(envf.read_text())
    P("## Environment\n")
    P("```json\n" + json.dumps({k: v for k, v in e.items() if k != "args"}, indent=1) + "\n```\n")
    P("Campaign args: `" + json.dumps(e.get("args")) + "`\n")

# ---- images
P("## Arms: source revision and app image per stack\n")
imgs = [json.loads(l) for l in (run / "images.jsonl").read_text().splitlines() if l.strip()] if (run / "images.jsonl").exists() else []
by_arm = {}
for i in imgs:
    by_arm.setdefault(i["arm"], set()).add(i["image_id"])
for arm in ARMS:
    P(f"- {arm}: image IDs seen {sorted(by_arm.get(arm, []))}; source revisions {sorted({i['source_revision'] for i in imgs if i['arm'] == arm})}")
images_differ = bool(by_arm.get("base")) and bool(by_arm.get("fix")) and not (by_arm["base"] & by_arm["fix"])
P(f"- base and fix image IDs differ: **{images_differ}**\n")

# ---- Part A
P("## Part A: index inventory on an empty database (after app start; and after one HTTP create)\n")
a_rows = []
for f in sorted(run.glob("partA-indexes-rep*-*.json")):
    j = json.loads(f.read_text())
    has_start = any("longURL" in ix["key"] for ix in j["indexes_after_start"]["urls"])
    has = any("longURL" in ix["key"] for ix in j["indexes"]["urls"])
    rep = int(re.search(r"rep(\d+)", f.name).group(1))
    a_rows.append((rep, j["arm"], has_start, has, j["http_status"], j["problem"]))
    P(f"- {f.name}: arm {j['arm']}; HTTP {j['http_status']}; urls indexes after start {[ix['name'] for ix in j['indexes_after_start']['urls']]}; "
      f"after create {[ix['name'] for ix in j['indexes']['urls']]}; unexpected-inventory problem: {j['problem']}")
P("")

# ---- criteria
def cell_valid_all(rs):
    return all(r["valid"] for r in rs)


def crit(valid_only):
    c = {}
    # 1: fix has longURL index on fresh DB (Part A), base does not; explain absent examines 0 docs at every N, every rep
    bad = []
    for rep in reps:
        a = [x for x in a_rows if x[0] == rep and x[1] == "fix"]
        if not a or not (a[0][2] and a[0][3] and a[0][4] == 200):
            bad.append(f"r{rep}: part A fix missing longURL index/HTTP")
        for n in sizes:
            rs = sel("C1", "fix", n, valid_only, rep)
            if not rs:
                bad.append(f"r{rep} N={n}: no valid fix C1"); continue
            r = rs[0]
            if not (r["docs_absent"] == 0 and "IXSCAN" in r["chain_absent"] and "longURL_1" in r["urls_indexes"]):
                bad.append(f"r{rep} N={n}: docs_absent={r['docs_absent']} chain={r['chain_absent']} indexes={r['urls_indexes']}")
    c[1] = (not bad, "; ".join(bad) if bad else f"fix: longURL index after start on an empty database and explain(absent) = IXSCAN, 0 docs examined at all {len(sizes)} sizes x {len(reps)} reps")
    # 2
    parts, ok = [], True
    for rep in reps:
        a, b = sel("C1", "fix", 1000, valid_only, rep), sel("C1", "fix", 1000000, valid_only, rep)
        if not a or not b:
            parts.append(f"r{rep}: missing"); ok = False; continue
        ratio = b[0]["p50"] / a[0]["p50"]
        parts.append(f"r{rep}: {b[0]['p50']:.3f}/{a[0]['p50']:.3f} = {ratio:.2f}x")
        ok &= ratio <= 2
    c[2] = (ok, "; ".join(parts))
    # 3
    parts, ok = [], True
    for rep in reps:
        f503 = sum(r["status_503"] for r in sel("C2", "fix", None, valid_only, rep))
        fn = len(sel("C2", "fix", None, valid_only, rep))
        b = sel("C2", "base", 1000000, valid_only, rep)
        b503 = b[0]["status_503"] if b else None
        parts.append(f"r{rep}: fix 503 total over {fn} C2 cells = {f503}; base 503 at N=1M = {b503}")
        ok &= (f503 == 0 and fn == len(sizes) and b503 is not None and b503 > 0)
    c[3] = (ok, "; ".join(parts))
    # 4
    fa = [r["p50"] for r in sel("C1", "fix", 1000, valid_only)]
    ba = [r["p50"] for r in sel("C1", "base", 1000, valid_only)]
    if fa and ba:
        mf, mb = statistics.median(fa), statistics.median(ba)
        regress = mf > mb * 1.10 and (mf - mb) > 0.10
        c[4] = (not regress, f"median C1 p50 at N=1,000: fix {mf:.3f} ms vs base {mb:.3f} ms (diff {mf-mb:+.3f} ms, {100*(mf/mb-1):+.1f}%); regression = both >10% and >0.10 ms")
    else:
        c[4] = (False, "missing")
    # 5
    d0 = [r["p99"] for r in sel("D0-redirect", "fix", None, valid_only)]
    d10 = [r["p99"] for r in sel("D10-redirect", "fix", None, valid_only)]
    if d0 and d10:
        m0, m10 = statistics.median(d0), statistics.median(d10)
        within = (m10 - m0) <= max(0.20 * m0, 0.25)
        c[5] = (within, f"median fix redirect p99: no creates {m0:.2f} ms, 10 creates/s {m10:.2f} ms (diff {m10-m0:+.2f} ms, {100*(m10/m0-1):+.1f}%); allowed: <= max(20% of own, 0.25 ms) = {max(0.2*m0,0.25):.2f} ms; per-rep D0 {d0} D10 {d10}")
    else:
        c[5] = (False, "missing")
    return c


names = {1: "fix has longURL index on a fresh database; explain(absent) examines 0 docs at every N",
         2: "fix C1 p50 at N=1M <= 2x its p50 at N=1k, every rep",
         3: "fix: no 503 in C2 at any N; base: 503s in C2 at N=1M (every rep)",
         4: "no small-collection regression: median fix C1 p50 at 1k not higher than base by both >10% and >0.10 ms",
         5: "part D: median fix redirect p99 with 10 creates/s within 20% or 0.25 ms of its own with 0 creates"}
for label, vo in (("valid cells only (declared)", True), ("sensitivity: all cells including invalid", False)):
    c = crit(vo)
    P(f"## Decision criteria: {label}\n")
    for k in range(1, 6):
        P(f"- Criterion {k} ({names[k]}): **{'HOLDS' if c[k][0] else 'FAILS'}** — {c[k][1]}")
    P(f"\n**Verdict on parts A-D ({label}): {'FIXED' if all(c[k][0] for k in c) else 'NOT FIXED (at least one criterion fails)'}**\n")

P("## Invalid cells\n")
inv = [r for r in rows if not r["valid"]]
P("None.\n" if not inv else "")
for r in inv:
    P(f"- rep{r['repetition']} N={r['N']} {r['arm']} {r['part']} ({r['cell_id']}): {r['reason']}")
P("")

# per-cell index inventory summary
P("## Index inventory per cell (after warm-up, before and after load)\n")
inv_counts = {}
for r in rows:
    j = json.loads((run / "cells" / r["cell_id"] / "indexes.json").read_text())
    for when in ("before", "after"):
        key = (r["arm"], "+".join(sorted(ix["name"] for ix in j[when]["urls"])))
        inv_counts[key] = inv_counts.get(key, 0) + 1
for (arm, names_), n_ in sorted(inv_counts.items()):
    P(f"- {arm}: urls indexes `{names_}` in {n_} cell-inventories")
P("")

# ---- C1
P("## C1: unloaded sequential creates (ms; median of repetitions and (min–max))\n")
P("| N | arm | reps | requests | p50 | p95 | p99 | 503s | scannedObjects delta | explain absent: stage / docs / ms | explain last: docs | mongo CPU% | app CPU% | per-rep p50 |")
P("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for n in sizes:
    for arm in ARMS:
        rs = sel("C1", arm, n)
        if not rs:
            continue
        P(f"| {n:,} | {arm} | {len(rs)} | {per_rep(rs,'requests','{:.0f}')} | {med_range([r['p50'] for r in rs])} | {med_range([r['p95'] for r in rs])} | "
          f"{med_range([r['p99'] for r in rs])} | {sum(r['status_503'] for r in rs)} | {med_range([r['scanned_objects_delta'] for r in rs],'{:.0f}')} | "
          f"{rs[0]['chain_absent']} / {med_range([r['docs_absent'] for r in rs],'{:.0f}')} / {med_range([r['ex']['absent']['ms'] for r in rs],'{:.0f}')} | "
          f"{med_range([r['docs_last'] for r in rs],'{:.0f}')} | {med_range([r['mongo_cpu'] for r in rs],'{:.0f}')} | {med_range([r['app_cpu'] for r in rs],'{:.0f}')} | {per_rep(rs,'p50','{:.3f}')} |")
P("")

# ---- C2
P("## C2: offered load 10 creates/s for 30 s (k6 constant arrival; latency ms over ALL responses incl. 503)\n")
P("| N | arm | reps | requests | ok_200 | 503 | other | dropped | p50 | p95 | p99 | max | mongo CPU% | app CPU% | host idle% |")
P("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for n in sizes:
    for arm in ARMS:
        rs = sel("C2", arm, n)
        if not rs:
            continue
        P(f"| {n:,} | {arm} | {len(rs)} | {med_range([r['requests'] for r in rs],'{:.0f}')} | {med_range([r['ok_200'] for r in rs],'{:.0f}')} | {med_range([r['status_503'] for r in rs],'{:.0f}')} | "
          f"{med_range([r['other'] for r in rs],'{:.0f}')} | {med_range([r['dropped'] for r in rs],'{:.0f}')} | {med_range([r['p50'] for r in rs],'{:.1f}')} | {med_range([r['p95'] for r in rs],'{:.1f}')} | "
          f"{med_range([r['p99'] for r in rs],'{:.1f}')} | {med_range([r['max_ms'] for r in rs],'{:.0f}')} | {med_range([r['mongo_cpu'] for r in rs],'{:.0f}')} | {med_range([r['app_cpu'] for r in rs],'{:.0f}')} | {med_range([r['host_idle'] for r in rs],'{:.0f}')} |")
P("\nPer-repetition C2 p50 / 503 / dropped:\n")
for n in sizes:
    for arm in ARMS:
        rs = sel("C2", arm, n)
        if rs:
            P(f"- N={n:,} {arm}: p50 {per_rep(rs,'p50','{:.1f}')}; 503 {per_rep(rs,'status_503','{:.0f}')}; dropped {per_rep(rs,'dropped','{:.0f}')}")
P("")

# ---- D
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
              f"{med_range([r['other'] for r in rs],'{:.0f}')} | {med_range([r['dropped'] for r in rs],'{:.0f}')} | {med_range([r['p50'] for r in rs],'{:.2f}')} | {med_range([r['p95'] for r in rs],'{:.2f}')} | "
              f"{med_range([r['p99'] for r in rs],'{:.2f}')} | {med_range([r['max_ms'] for r in rs],'{:.0f}')} | {med_range([r['mongo_cpu'] for r in rs],'{:.0f}')} | {med_range([r['app_cpu'] for r in rs],'{:.0f}')} | {med_range([r['redis_cpu'] for r in rs],'{:.0f}')} | {med_range([r['host_idle'] for r in rs],'{:.0f}')} |")
    P("\nPer-repetition D values:\n")
    for part in dparts:
        for arm in ARMS:
            rs = [r for r in rows if r["part"] == part and r["arm"] == arm]
            if rs:
                P(f"- {arm} {part}: p50 {per_rep(rs,'p50','{:.2f}')}; p99 {per_rep(rs,'p99','{:.2f}')}; 503 {per_rep(rs,'status_503','{:.0f}')}; valid {[r['valid'] for r in sorted(rs,key=lambda x:x['repetition'])]}")
    P("")

# ---- secondary
P("## Secondary: smallest tested N with any 503 (C1 or C2, any valid repetition)\n")
for arm in ARMS:
    hit = [n for n in sizes if any(r["status_503"] for p in ("C1", "C2") for r in sel(p, arm, n))]
    P(f"- {arm}: {min(hit):,}" if hit else f"- {arm}: none in tested sizes")
P("")
P("## Per-cell drain time (> 1 s)\n")
for r in rows:
    if r["drain_s"] and r["drain_s"] > 1:
        P(f"- {r['cell_id']} {r['part']}: {r['drain_s']} s")
P("")

# ---- Part E
def epoch(s):
    s = s.strip()
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z", s)
    return datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp() + (float("0" + m.group(2)) if m.group(2) else 0.0)


if parte:
    P("## Part E: existing 3,000,000-document database without the longURL index (fix only; exploratory)\n")
    for rd in sorted(parte.glob("E-rep*")):
        S = json.loads((rd / "summary.json").read_text())
        P(f"### {rd.name}\n")
        if "error" in S:
            P(f"- ERROR: {S['error']}")
        P(f"- before E1 (database seeded, app never started): longURL index present = {S.get('seed_has_longurl_index')}")
        e1 = S.get("E1")
        if e1:
            P(f"- E1 (STARTUP_TIMEOUT {e1['startup_timeout_env']}): start→first /livez 200 = {e1.get('start_to_first_200_s')} s; index after = {e1['indexes_after']}; image {e1.get('image_id')}; warnings: {e1['warnings'] or 'none'}")
        e2 = S.get("E2")
        if e2:
            t_start = epoch(e2["container_started_at"])
            P(f"- E2 pre-state indexes {S.get('E2_pre_indexes')}; (STARTUP_TIMEOUT {e2['startup_timeout_env']}): serves = {bool(e2['first_livez_200_epoch'])}; start→first 200 = {e2.get('start_to_first_200_s')} s; app state {e2.get('app_exit')}")
            P(f"  - warnings: {e2['warnings'] or 'none'}")
            P(f"  - probe (sent right after first 200): {json.dumps(e2.get('probe'))}")
            polls = []
            for line in (rd / "E2-mongo-polls.jsonl").read_text().splitlines():
                if line.startswith("{"):
                    try:
                        polls.append(json.loads(line))
                    except Exception:
                        pass
            polls = [p for p in polls if "ops" in p]
            def active(p):
                return any(("createIndexes" in json.dumps(o)) or o.get("msg") for o in p["ops"] if "err" not in o)
            def done(p):   # the index is listed AND no index build is running (an in-progress index is also listed by listIndexes)
                return (not active(p)) and any(x.get("name") == "longURL_1" for x in p["ix"])
            t_warn = None
            for l in (rd / "E2-app.log").read_text().splitlines():
                if "longURL index not confirmed" in l:
                    t_warn = epoch(l.split(" ", 1)[0]); break
            act = [p["t"] / 1000 for p in polls if active(p)]
            dn = [p["t"] / 1000 for p in polls if done(p)]
            tbase = t_start
            P(f"  - mongo polls: {len(polls)} over {polls[-1]['t']/1000 - polls[0]['t']/1000:.1f} s; times below are seconds after container start" if polls else "  - no mongo polls")
            if polls:
                P(f"  - app warning logged at +{(t_warn - tbase):.2f} s" if t_warn else "  - no startup-index warning logged")
                P(f"  - build visible in currentOp in {len(act)} polls: first +{(act[0]-tbase):.2f} s, last +{(act[-1]-tbase):.2f} s" if act else "  - build never visible in polls")
                if t_warn and act:
                    P(f"  - build last visible {act[-1]-t_warn:+.2f} s relative to the app warning")
                mt = [o.get("command", {}).get("maxTimeMS") for p in polls for o in p["ops"] if "err" not in o and o.get("command", {}).get("maxTimeMS")]
                if mt:
                    P(f"  - createIndexes carried maxTimeMS = {sorted({m['low'] if isinstance(m, dict) else m for m in mt})} ms (set by the client from its context deadline)")
                prog = [o.get("progress") for p in polls for o in p["ops"] if "err" not in o and o.get("progress")]
                if prog:
                    P(f"  - last observed build progress: {prog[-1]['done']}/{prog[-1]['total']}")
                P(f"  - longURL_1 listed with no build running first at +{(dn[0]-tbase):.2f} s" if dn else "  - longURL_1 never listed as a completed index during the poll window")
                active_at_end = any(active(p) for p in polls[-3:])
                final_has_index = any(x.get("name") == "longURL_1" for x in polls[-1]["ix"])
                if dn and t_warn and dn[0] <= t_warn:
                    cls = "FINISHED BEFORE THE TIMEOUT"
                elif dn:
                    cls = "BUILD CONTINUED past the timeout and completed server-side (index present)"
                elif active_at_end:
                    cls = "BUILD CONTINUED past the timeout and was still running when the poll window ended"
                elif act and not final_has_index:
                    cls = f"BUILD ABORTED (running until {act[-1]-t_warn:+.2f} s relative to the warning, then gone; index never listed; final inventory {e2['indexes_after_window']})"
                else:
                    cls = "NO BUILD OBSERVED"
                P(f"  - **classification (rule: see script): {cls}**")
            P(f"  - index after the {len(polls)}-poll window: {e2['indexes_after_window']}")
            P(f"  - app container /livez poll series: {rd.name}/E2-livez-polls.csv; raw Mongo polls: {rd.name}/E2-mongo-polls.jsonl")
        e3 = S.get("E3")
        if e3:
            P(f"- E3 pre-state indexes {S.get('E3_pre_indexes')}; (STARTUP_TIMEOUT {e3['startup_timeout_env']}): start→first 200 = {e3.get('start_to_first_200_s')} s; index after = {e3['indexes_after']}; warnings: {e3['warnings'] or 'none'}")
        P("")

print("\n".join(out))
