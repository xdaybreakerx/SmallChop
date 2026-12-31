#!/usr/bin/env python3
"""Link-creation scaling harness (protocol: ../PROTOCOL.md). Runs ON dione, stdlib only.

Harness files live outside the clone; the clone is only used as the compose project directory.
Usage:  bench.py run --out DIR [--sizes ...] [--reps 3] ...   |   bench.py selftest --out DIR
"""
import argparse, csv, http.client, json, math, os, re, signal, socket, subprocess, sys, time, traceback
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
BASE = HERE.parent                      # ~/smallchop-longurl-20261231
ROOT = BASE / "clone"
K6 = BASE / "k6" / "k6"
PROJECT = "smallchop-local-benchmark-longurl"
ALPHABET = "bcdfghjklmnpqrstvwxyzBCDFGHJKLMNPQRSTVWXYZ0123456789"
ABSENT_URL = "https://example.com/longurl-absent-probe/never-stored"
COLUMNS = ["repetition", "N", "arm", "part", "requests", "ok_200", "status_503", "other", "p50_ms", "p95_ms",
           "p99_ms", "max_ms", "dropped", "mongo_cpu", "app_cpu", "redis_cpu", "host_idle", "docs_examined_absent",
           "docs_examined_last", "stage", "explain_ms", "scanned_objects_delta", "valid", "reason",
           "mongo_cpu_max", "app_cpu_max", "redis_cpu_max", "cell_id", "start_utc", "drain_s"]


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(n):
    s = ""
    while n:
        n, d = divmod(n, len(ALPHABET))
        s = ALPHABET[d] + s
    return s


def pct(sorted_vals, q):
    """Linear-interpolation percentile (numpy type 7)."""
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


class HostBusy(Exception):
    pass


class CleanupMismatch(Exception):
    pass


def sh(cmd, timeout=180, check=True, env=None, cwd=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd)
    if check and r.returncode:
        raise RuntimeError(f"command failed ({r.returncode}): {' '.join(cmd[:4])}\n{r.stdout[-500:]}\n{r.stderr[-1500:]}")
    return (r.stdout + r.stderr) if not check else r.stdout


def cpu_times():
    f = open("/proc/stat").readline().split()[1:]
    v = list(map(int, f))
    return v[3], sum(v)  # idle, total


def idle_between(a, b):
    di, dt = b[0] - a[0], b[1] - a[1]
    return 100.0 * di / dt if dt else 100.0


class Stack:
    def __init__(self, out: Path, work: Path, rates_high=1_000_000):
        self.out, self.work = out, work
        work.mkdir(parents=True, exist_ok=True)
        os.chmod(work, 0o700)
        self.env_file = work / "benchmark.env"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.target = f"http://127.0.0.1:{self.port}"
        self.prefix = ["docker", "compose", "--project-directory", str(ROOT), "--env-file", str(self.env_file),
                       "--project-name", PROJECT, "-f", "deploy/compose.local.yml", "-f", "benchmarks/compose.yml",
                       "-f", "benchmarks/direct.yml"]
        self.log = (out / "lifecycle.log").open("a")
        self.started = False
        self.cache = "true"
        self.rate = rates_high
        self.penv = {k: v for k, v in os.environ.items()
                     if not k.startswith(("COMPOSE_", "BENCH_", "LOCAL_", "MONGO_", "REDIS_", "CREATE_", "REDIRECT_"))}

    # ---- plumbing
    def run(self, cmd, timeout=180, check=True):
        r = subprocess.run(cmd, cwd=ROOT, env=self.penv, capture_output=True, text=True, timeout=timeout)
        self.log.write(f"$ {' '.join(cmd[:8])}\n{r.stdout[-3000:]}{r.stderr[-3000:]}\n")
        self.log.flush()
        if check and r.returncode:
            raise RuntimeError(f"failed ({r.returncode}): {' '.join(cmd[:6])} :: {r.stderr[-800:]}")
        return r.stdout.strip()

    def compose(self, *a, timeout=180):
        return self.run(self.prefix + list(a), timeout)

    def configure(self):
        text = (ROOT / "deploy/env/local.env.example").read_text()
        vals = {"LOCAL_HTTP_PORT": str(self.port), "LOCAL_PROXY_SUBNET": "172.30.87.0/29",
                "LOCAL_PROXY_IP": "172.30.87.2", "LOCAL_APP_PROXY_IP": "172.30.87.3",
                "CREATE_RATE_PER_SECOND": str(self.rate), "CREATE_RATE_BURST": str(self.rate),
                "REDIRECT_RATE_PER_SECOND": str(self.rate), "REDIRECT_RATE_BURST": str(self.rate),
                "BENCH_CACHE_ENABLED": self.cache, "BENCH_ENV_FILE": str(self.env_file), "BENCH_CADDY_CPUS": "1"}
        lines = [l for l in text.splitlines() if l.split("=", 1)[0] not in vals]
        self.env_file.write_text("\n".join(lines + [f"{k}={v}" for k, v in vals.items()]) + "\n")
        os.chmod(self.env_file, 0o600)

    def preflight_clean(self):
        for kind, cmd in [("containers", ["ps", "-aq"]), ("volumes", ["volume", "ls", "-q"]),
                          ("networks", ["network", "ls", "-q"])]:
            if self.run(["docker"] + cmd + ["--filter", f"label=com.docker.compose.project={PROJECT}"]):
                raise RuntimeError(f"existing {kind} with project label {PROJECT}: refusing to start")

    def start(self):
        self.preflight_clean()
        self.configure()
        self.compose("config", "--quiet")
        self.started = True
        self.compose("up", "--build", "-d", "--wait", "--wait-timeout", "180", timeout=900)
        self.refresh_ids()

    def recreate_app(self, cache):
        self.cache = cache
        self.configure()
        self.compose("up", "--no-deps", "--force-recreate", "-d", "--wait", "--wait-timeout", "90", timeout=200)
        self.refresh_ids()

    def refresh_ids(self):
        self.ids = {s: self.compose("ps", "-q", s) for s in ("app", "mongo", "redis")}
        self.names = {s: self.run(["docker", "inspect", "-f", "{{.Name}}", c]).lstrip("/") for s, c in self.ids.items()}

    def health(self):
        out = {}
        for s, c in self.ids.items():
            out[s] = self.run(["docker", "inspect", "-f",
                               "{{.Id}}|{{.RestartCount}}|{{.State.StartedAt}}|{{.State.OOMKilled}}|{{.State.Status}}", c])
        return out

    PRE = ("const admin=db.getSiblingDB('admin');"
           "if(!admin.auth(process.env.MONGO_INITDB_ROOT_USERNAME,process.env.MONGO_INITDB_ROOT_PASSWORD))throw new Error('auth');"
           "const d=db.getSiblingDB(process.env.MONGO_DB_NAME);const L=(x)=>NumberLong(String(x));")

    def mongo(self, js, timeout=900):
        return self.compose("exec", "-T", "mongo", "mongosh", "--quiet", "--eval", self.PRE + js, timeout=timeout)

    def mongo_json(self, js, timeout=900):
        out = self.mongo(js, timeout)
        for line in reversed(out.splitlines()):
            if line.startswith(("{", "[")):
                return json.loads(line)
        raise RuntimeError("no JSON from mongosh: " + out[-500:])

    def app_metrics(self):
        return self.compose("exec", "-T", "app", "wget", "-qO-", "http://127.0.0.1:9090/metrics", timeout=30)

    def project_volumes(self):
        cs = self.run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}"], check=False).split()
        vols = set()
        for c in cs:
            out = self.run(["docker", "inspect", "-f", '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}', c], check=False)
            vols.update(out.split())
        return vols

    def close(self):
        try:
            if self.started:
                try:
                    vols = self.project_volumes()
                except Exception:
                    vols = set()
                self.compose("down", "--volumes", "--remove-orphans", timeout=300)
                # Anonymous volumes (mongo's /data/configdb) can survive `down -v`; remove only those this project's containers mounted.
                for v in vols:
                    self.run(["docker", "volume", "rm", v], check=False)
                self.started = False
        finally:
            self.log.flush()


# ------------------------------------------------------------------ data helpers
def seed_to(st, cur, n):
    """Server-side generation of seed.js-shaped docs cur+1..n; sets counter; verifies count."""
    lo = cur + 1
    while lo <= n:
        hi = min(lo + 99_999, n)
        st.mongo("d.aggregate([{$documents:[{a:1}]},{$set:{n:{$range:[%d,%d]}}},{$unwind:'$n'},"
                 "{$project:{_id:{$toLong:'$n'},longURL:{$concat:['https://example.com/benchmark/',{$toString:'$n'},"
                 "'/a%%2Fb?x=1&x=2#section']},createdAt:{$toDate:'2026-01-01T00:00:00Z'}}},"
                 "{$merge:{into:'urls',on:'_id',whenMatched:'fail',whenNotMatched:'insert'}}]).toArray();" % (lo, hi + 1))
        lo = hi + 1
    r = restore(st, n, token=None)
    return r


def restore(st, n, token):
    """Delete _id>n, reset counter to n, verify. Returns pre-cleanup stats. Raises CleanupMismatch."""
    js = ("const pre=d.urls.find({_id:{$gt:L(%d)}},{longURL:1}).toArray();"
          "const set=new Set(pre.map(x=>x.longURL));"
          "const prefix=%s;"
          "const stats={new_count:pre.length,distinct:set.size,token_match:prefix?pre.filter(x=>x.longURL.startsWith(prefix)).length:null,"
          "min_id:pre.length?Number(pre[0]._id):null,seq_before:(d.counters.findOne({_id:'url_counter'})||{}).seq===undefined?null:Number(d.counters.findOne({_id:'url_counter'}).seq)};"
          "d.urls.deleteMany({_id:{$gt:L(%d)}});"
          "d.counters.replaceOne({_id:'url_counter'},{_id:'url_counter',seq:L(%d)},{upsert:true});"
          "stats.count_after=d.urls.countDocuments({});stats.seq_after=Number(d.counters.findOne({_id:'url_counter'}).seq);"
          "stats.max_id_after=Number(d.urls.find({},{_id:1}).sort({_id:-1}).limit(1).toArray()[0]._id);"
          "print(JSON.stringify(stats));" % (n, json.dumps(token) if token else "null", n, n))
    s = st.mongo_json(js)
    if s["count_after"] != n or s["seq_after"] != n or s["max_id_after"] != n:
        raise CleanupMismatch(f"after cleanup count={s['count_after']} seq={s['seq_after']} max_id={s['max_id_after']} expected {n}")
    return s


def warm(st):
    # Server-side full read of every document (mongosh itcount of 3M docs OOM-killed mongosh in the 1 GiB container).
    st.mongo("print(JSON.stringify(d.urls.aggregate([{$group:{_id:null,n:{$sum:1},b:{$sum:{$bsonSize:'$$ROOT'}}}}],{allowDiskUse:true}).toArray()[0]));", timeout=900)


def quiesce(st, max_s=180):
    """Wait until no active operation on urls/counters remains (abandoned server-side scans). Returns seconds waited."""
    t0 = time.time()
    while True:
        r = st.mongo_json("const ops=admin.aggregate([{$currentOp:{allUsers:true}},{$match:{active:true,ns:/\\.(urls|counters)$/}}]).toArray();"
                          "print(JSON.stringify({n:ops.length}));", 60)
        if r["n"] == 0:
            return round(time.time() - t0, 1)
        if time.time() - t0 > max_s:
            return round(time.time() - t0, 1)
        time.sleep(1)


def index_inventory(st):
    return st.mongo_json("print(JSON.stringify({urls:d.urls.getIndexes(),counters:d.counters.getIndexes()}));")


def has_longurl_index(inv):
    return any("longURL" in ix["key"] for ix in inv["urls"])


def make_index(st):
    st.mongo("d.urls.createIndex({longURL:1},{name:'longURL_1'});print('{}');", 1800)
    inv = index_inventory(st)
    if not has_longurl_index(inv):
        raise RuntimeError("index arm: longURL index not present after createIndex")
    return inv


def drop_index(st):
    st.mongo("d.urls.dropIndex('longURL_1');print('{}');", 600)
    if has_longurl_index(index_inventory(st)):
        raise RuntimeError("longURL index still present after drop")


def query_exec(st):
    return st.mongo_json("const m=admin.runCommand({serverStatus:1}).metrics;const q=m.queryExecutor;"
                         "print(JSON.stringify({queryExecutor:{scanned:Number(q.scanned),scannedObjects:Number(q.scannedObjects),"
                         "collectionScansTotal:Number(q.collectionScans.total),collectionScansNonTailable:Number(q.collectionScans.nonTailable)},"
                         "document:{returned:Number(m.document.returned),inserted:Number(m.document.inserted),deleted:Number(m.document.deleted)}}));")


def explain(st, n):
    js = ("function chain(p){if(p&&p.queryPlan)p=p.queryPlan;const a=[];while(p){a.push(p.stage);p=p.inputStage||(p.inputStages&&p.inputStages[0]);}return a.join('>');}"
          "function ex(x){const e=d.urls.find({longURL:x}).limit(1).explain('executionStats');"
          "return {chain:chain(e.queryPlanner.winningPlan),docs:Number(e.executionStats.totalDocsExamined),keys:Number(e.executionStats.totalKeysExamined),"
          "ms:Number(e.executionStats.executionTimeMillis),nReturned:Number(e.executionStats.nReturned),full:e};}"
          "print(JSON.stringify({absent:ex(%s),last:ex(%s)}));" % (json.dumps(ABSENT_URL),
                                                                    json.dumps(f"https://example.com/benchmark/{n}/a%2Fb?x=1&x=2#section")))
    return st.mongo_json(js, 900)


# ------------------------------------------------------------------ load generators
def c1_run(st, token, max_req, max_s, url_fn=None):
    """One client, sequential POST /shorten. Returns list of (i,status,latency_ms,code,valid)."""
    def conn():
        return http.client.HTTPConnection("127.0.0.1", st.port, timeout=10)
    c = conn()
    rows, t_end = [], time.monotonic() + max_s
    for i in range(max_req):
        if time.monotonic() >= t_end:
            break
        url = url_fn(i) if url_fn else f"https://example.com/longurl/{token}/{i}"
        body = urlencode({"url": url})
        t0 = time.perf_counter()
        try:
            c.request("POST", "/shorten", body, {"Content-Type": "application/x-www-form-urlencoded"})
            r = c.getresponse()
            data = r.read().decode("utf8", "replace")
            status = r.status
        except Exception:
            status, data = 0, ""
            c.close()
            c = conn()
        lat = (time.perf_counter() - t0) * 1000
        m = re.search(r'href="/r/([A-Za-z0-9]+)"', data) if status == 200 else None
        rows.append((i, status, lat, m.group(1) if m else "", bool(m)))
    c.close()
    return rows


class Sampler:
    """docker stats stream; CPU summary uses only samples timestamped inside [t_start, t_end] (the load window)."""
    def __init__(self, st, path):
        self.st, self.path = st, path
        self.t_start = self.t_end = None
        self.lines = []

    def __enter__(self):
        import threading
        self.f = open(self.path, "w")
        self.p = subprocess.Popen(["docker", "stats", "--format", "{{json .}}", *self.st.names.values()],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        def pump():
            for line in self.p.stdout:
                self.lines.append((time.monotonic(), line))
                self.f.write(f"{time.monotonic():.3f} {line}")
        self.th = threading.Thread(target=pump, daemon=True)
        self.th.start()
        time.sleep(2.5)
        return self

    def begin(self):
        self.t_start = time.monotonic()
        return cpu_times()

    def end(self):
        self.t_end = time.monotonic()
        return cpu_times()

    def __exit__(self, *a):
        time.sleep(2.5)
        self.p.terminate()   # only the process we started
        try:
            self.p.wait(10)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.th.join(5)
        self.f.close()

    def summary(self):
        acc = {}
        for t, line in self.lines:
            if self.t_start is None or self.t_end is None or not (self.t_start <= t <= self.t_end + 2.0):
                continue
            line = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line).strip()
            if not line.startswith("{"):
                continue
            try:
                j = json.loads(line)
                cpu = float(j["CPUPerc"].rstrip("%"))
            except Exception:
                continue
            for svc in ("app", "mongo", "redis"):
                if f"-{svc}-" in j["Name"]:
                    acc.setdefault(svc, []).append(cpu)
        return {s: (sum(v) / len(v), max(v)) for s, v in acc.items() if v}


def k6_run(st, outdir, cfg, hard_timeout):
    outdir.mkdir(parents=True, exist_ok=True)
    summary = outdir / "k6-summary.json"
    env = dict(st.penv)
    env.update(BENCH_CONFIG=json.dumps(cfg), BENCH_SUMMARY=str(summary), BENCH_FIXTURES=str(cfg["fixtures"]))
    with (outdir / "k6-console.log").open("w") as lg:
        p = subprocess.Popen([str(K6), "run", "--quiet", "--no-usage-report", str(HERE / "load.js")], env=env,
                             stdout=lg, stderr=subprocess.STDOUT, start_new_session=True, cwd=outdir)
        try:
            rc = p.wait(hard_timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGTERM)   # process group of the k6 we started
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
            rc = -9
    if not summary.exists():
        raise RuntimeError(f"k6 produced no summary (rc={rc})")
    return json.loads(summary.read_text()), rc


def kv(summary, name, key="count", default=0):
    m = summary["metrics"].get(name)
    return m["values"].get(key, default) if m else default


def wait_idle(st, log, max_wait=900):
    t0 = time.time()
    while True:
        a = cpu_times(); time.sleep(5); b = cpu_times()
        idle = idle_between(a, b)
        if idle >= 90:
            return idle
        top = sh(["top", "-bn1", "-w", "200"], 30, check=False).splitlines()[:16]
        log.write(f"{utc()} host busy idle={idle:.1f}\n" + "\n".join(top) + "\n"); log.flush()
        if time.time() - t0 > max_wait:
            raise HostBusy(f"host not idle (idle={idle:.1f}%) after {max_wait}s")
        time.sleep(25)


# ------------------------------------------------------------------ campaign
class Campaign:
    def __init__(self, args):
        self.a = args
        self.out = Path(args.out)
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "cells").mkdir(exist_ok=True)
        self.csvf = (self.out / "points.csv").open("a", newline="")
        self.w = csv.DictWriter(self.csvf, fieldnames=COLUMNS)
        if self.csvf.tell() == 0:
            self.w.writeheader()
        self.tokens = set()
        self.clog = (self.out / "campaign.log").open("a")
        self.idlelog = (self.out / "idle-checks.log").open("a")
        self.deadline = time.time() + args.max_seconds

    def log(self, msg):
        line = f"{utc()} {msg}"
        print(line, flush=True)
        self.clog.write(line + "\n"); self.clog.flush()

    def token(self, rep, arm, n, part):
        t = f"r{rep}-{arm}-n{n}-{part}"
        if t in self.tokens:
            raise RuntimeError(f"token reuse {t}")
        self.tokens.add(t)
        return t

    def row(self, **kw):
        r = {c: "" for c in COLUMNS}
        r.update(kw)
        self.w.writerow(r); self.csvf.flush()

    def check_deadline(self):
        if time.time() > self.deadline:
            raise TimeoutError("campaign hard deadline reached")

    # ---- one measured cell wrapper: returns (health_before/after reasons)
    def cell_common_start(self, st):
        self.check_deadline()
        idle = wait_idle(st, self.idlelog)
        self.idlelog.write(f"{utc()} idle ok {idle:.1f}\n"); self.idlelog.flush()
        warm(st)
        return st.health()

    def restart_reasons(self, before, after):
        rs = []
        for s in before:
            b, a = before[s].split("|"), after[s].split("|")
            if b[0] != a[0] or b[1] != a[1] or b[2] != a[2] or a[3] != "false" or a[4] != "running":
                rs.append(f"{s} restarted/changed ({before[s]} -> {after[s]})")
        return rs

    def metrics_delta(self, m0, m1):
        def grab(t):
            d = {}
            for l in t.splitlines():
                if l.startswith(("smallchop_dependency_failures_total", "smallchop_http_requests_total", "smallchop_rate_limited")):
                    k, v = l.rsplit(" ", 1)
                    d[k] = float(v)
            return d
        a, b = grab(m0), grab(m1)
        return {k: b[k] - a.get(k, 0) for k in b if b[k] - a.get(k, 0)}

    def c1_cell(self, st, rep, arm, n, ex_cache):
        part = "C1"
        cid = f"r{rep}-n{n}-{arm}-{part}"
        cd = self.out / "cells" / cid; cd.mkdir(parents=True, exist_ok=True)
        token = self.token(rep, arm, n, part)
        reasons = []
        h0 = self.cell_common_start(st)
        ex = explain(st, n)
        (cd / "explain.json").write_text(json.dumps(ex, indent=1))
        q0 = query_exec(st)
        m0 = st.app_metrics()
        start = utc()
        with Sampler(st, cd / "docker-stats.jsonl") as sm:
            t0 = sm.begin()
            rows = c1_run(st, token, self.a.c1_max, self.a.c1_secs)
            t1 = sm.end()
        q1 = query_exec(st)
        m1 = st.app_metrics()
        cpu = sm.summary()
        with (cd / "c1-latencies.csv").open("w", newline="") as f:
            cw = csv.writer(f); cw.writerow(["i", "status", "latency_ms", "code", "valid"]); cw.writerows(rows)
        h1 = st.health()
        reasons += self.restart_reasons(h0, h1)
        drain = quiesce(st)
        try:
            stats = restore(st, n, f"https://example.com/longurl/{token}/")
        except CleanupMismatch as e:
            reasons.append(str(e)); stats = {}
        ok = sum(1 for r in rows if r[1] == 200 and r[4])
        s503 = sum(1 for r in rows if r[1] == 503)
        other = len(rows) - ok - s503
        if other:
            reasons.append(f"{other} responses neither valid-200 nor 503 (statuses {sorted({r[1] for r in rows if not (r[4] and r[1]==200) and r[1]!=503})})")
        codes = [r[3] for r in rows if r[4]]
        if len(codes) != len(set(codes)):
            reasons.append("duplicate short codes returned (URLs not unique?)")
        if stats and (stats["new_count"] < ok or stats["new_count"] != stats["distinct"] or stats["token_match"] != stats["new_count"]):
            reasons.append(f"doc accounting off {stats}")
        idle = idle_between(t0, t1)
        if idle < 10:
            reasons.append(f"host idle {idle:.1f}% < 10")
        lat = sorted(r[2] for r in rows)
        (cd / "cell.json").write_text(json.dumps(dict(start=start, token=token, health_before=h0, health_after=h1,
                                                       query_exec_before=q0, query_exec_after=q1, metrics_delta=self.metrics_delta(m0, m1),
                                                       cleanup=stats, drain_s=drain, cpu=cpu), indent=1))
        (cd / "app-metrics-before.txt").write_text(m0); (cd / "app-metrics-after.txt").write_text(m1)
        sd = q1["queryExecutor"]["scannedObjects"] - q0["queryExecutor"]["scannedObjects"]
        self.row(repetition=rep, N=n, arm=arm, part=part, requests=len(rows), ok_200=ok, status_503=s503, other=other,
                 p50_ms=round(pct(lat, 50), 3), p95_ms=round(pct(lat, 95), 3), p99_ms=round(pct(lat, 99), 3),
                 max_ms=round(lat[-1], 3), dropped=0,
                 mongo_cpu=round(cpu.get("mongo", (0, 0))[0], 1), app_cpu=round(cpu.get("app", (0, 0))[0], 1),
                 redis_cpu=round(cpu.get("redis", (0, 0))[0], 1), host_idle=round(idle, 1),
                 docs_examined_absent=ex["absent"]["docs"], docs_examined_last=ex["last"]["docs"],
                 stage=ex["absent"]["chain"], explain_ms=ex["absent"]["ms"], scanned_objects_delta=sd,
                 valid=not reasons, reason="; ".join(reasons),
                 mongo_cpu_max=round(cpu.get("mongo", (0, 0))[1], 1), app_cpu_max=round(cpu.get("app", (0, 0))[1], 1),
                 redis_cpu_max=round(cpu.get("redis", (0, 0))[1], 1), cell_id=cid, start_utc=start, drain_s=drain)
        self.log(f"{cid}: n={len(rows)} ok={ok} 503={s503} p50={pct(lat,50):.1f}ms p95={pct(lat,95):.1f}ms idle={idle:.0f}% "
                 f"stage={ex['absent']['chain']} docs_absent={ex['absent']['docs']} valid={not reasons} {'; '.join(reasons)}")

    def k6_cell(self, st, rep, arm, n, part, create_rate, redirect_rate, secs, fixtures):
        cid = f"r{rep}-n{n}-{arm}-{part}"
        cd = self.out / "cells" / cid; cd.mkdir(parents=True, exist_ok=True)
        token = self.token(rep, arm, n, part)
        reasons = []
        h0 = self.cell_common_start(st)
        m0 = st.app_metrics()
        start = utc()
        cfg = dict(target=st.target, create_rate=create_rate, redirect_rate=redirect_rate, duration=secs, token=token,
                   vus=100, max_vus=400, timeout_ms=5000, fixtures=str(fixtures), fixtures_n=1000)
        (cd / "k6-config.json").write_text(json.dumps(cfg, indent=1))
        with Sampler(st, cd / "docker-stats.jsonl") as sm:
            t0 = sm.begin()
            summ, rc = k6_run(st, cd, cfg, secs + 60)
            t1 = sm.end()
        m1 = st.app_metrics()
        cpu = sm.summary()
        h1 = st.health()
        reasons += self.restart_reasons(h0, h1)
        drain = quiesce(st)
        try:
            stats = restore(st, n, f"https://example.com/longurl/{token}/")
        except CleanupMismatch as e:
            reasons.append(str(e)); stats = {}
        idle = idle_between(t0, t1)
        if idle < 10:
            reasons.append(f"host idle {idle:.1f}% < 10")
        scen = []
        if create_rate:
            scen.append(("create", "200"))
        if redirect_rate:
            scen.append(("redirect", "308"))
        rowdata = []
        for sc, okcode in scen:
            reqs = int(kv(summ, f"{sc}_n"))
            ok = int(kv(summ, f"{sc}_ok"))
            s503 = int(kv(summ, f"{sc}_status_503"))
            other = reqs - ok - s503
            srow = {s: int(kv(summ, f"{sc}_status_{s}")) for s in (200, 308, 400, 429, 500, 502, 503, 504, 0)}
            drop = int(kv(summ, "dropped_iterations{scenario:%s}" % sc))
            lat = lambda k: kv(summ, f"{sc}_lat", k, None)
            r = dict(sc=sc, reqs=reqs, ok=ok, s503=s503, other=other, statuses=srow, dropped=drop,
                     p50=lat("med"), p95=lat("p(95)"), p99=lat("p(99)"), mx=lat("max"),
                     invalid=int(kv(summ, f"{sc}_invalid")))
            rowdata.append(r)
            rr = []
            if other:
                rr.append(f"{sc}: {other} responses neither valid-{okcode} nor 503 ({ {k: v for k, v in srow.items() if v and k not in (int(okcode), 503)} }, invalid={r['invalid']})")
            if reqs == 0:
                rr.append(f"{sc}: no requests recorded")
            r["reasons"] = rr
        if create_rate:
            c = next(r for r in rowdata if r["sc"] == "create")
            if stats and (stats["new_count"] < c["ok"] or stats["new_count"] != stats["distinct"] or stats["token_match"] != stats["new_count"]):
                reasons.append(f"doc accounting off {stats}")
        elif stats and stats["new_count"]:
            reasons.append(f"unexpected new docs in redirect-only cell {stats}")
        (cd / "cell.json").write_text(json.dumps(dict(start=start, token=token, k6_rc=rc, health_before=h0, health_after=h1,
                                                       metrics_delta=self.metrics_delta(m0, m1), cleanup=stats, drain_s=drain,
                                                       cpu=cpu, rows=rowdata), indent=1))
        (cd / "app-metrics-before.txt").write_text(m0); (cd / "app-metrics-after.txt").write_text(m1)
        for r in rowdata:
            part_name = part if part == "C2" else f"{part}-{r['sc']}"
            allr = reasons + r["reasons"]
            rnd = lambda x: None if x is None else round(x, 3)
            self.row(repetition=rep, N=n, arm=arm, part=part_name, requests=r["reqs"], ok_200=r["ok"], status_503=r["s503"],
                     other=r["other"], p50_ms=rnd(r["p50"]), p95_ms=rnd(r["p95"]), p99_ms=rnd(r["p99"]), max_ms=rnd(r["mx"]),
                     dropped=r["dropped"], mongo_cpu=round(cpu.get("mongo", (0, 0))[0], 1), app_cpu=round(cpu.get("app", (0, 0))[0], 1),
                     redis_cpu=round(cpu.get("redis", (0, 0))[0], 1), host_idle=round(idle, 1), valid=not allr, reason="; ".join(allr),
                     mongo_cpu_max=round(cpu.get("mongo", (0, 0))[1], 1), app_cpu_max=round(cpu.get("app", (0, 0))[1], 1),
                     redis_cpu_max=round(cpu.get("redis", (0, 0))[1], 1), cell_id=cid, start_utc=start, drain_s=drain)
            self.log(f"{cid}/{r['sc']}: req={r['reqs']} ok={r['ok']} 503={r['s503']} other={r['other']} drop={r['dropped']} "
                     f"p50={r['p50']} p99={r['p99']} idle={idle:.0f}% valid={not allr} {'; '.join(allr)}")

    # ---- repetition
    def repetition(self, rep):
        a = self.a
        order = ["index", "none"] if rep == 2 else ["none", "index"]
        work = BASE / "work" / f"{self.out.name}-rep{rep}"
        st = Stack(self.out, work)
        fixtures = self.out / "fixtures-1000.json"
        if not fixtures.exists():
            fixtures.write_text(json.dumps([dict(id=i, code=encode(i), destination=f"https://example.com/benchmark/{i}/a%2Fb?x=1&x=2#section")
                                            for i in range(1, 1001)]))
        try:
            self.log(f"=== repetition {rep} order {order}")
            st.start()
            if rep == 1 or not (self.out / "environment.json").exists():
                self.environment(st)
            # Part A: index inventory on an empty database, one link through HTTP
            rows = c1_run(st, f"partA-r{rep}", 1, 30)
            assert rows and rows[0][1] == 200 and rows[0][4], f"Part A create failed: {rows}"
            inv = index_inventory(st)
            (self.out / f"partA-indexes-rep{rep}.json").write_text(json.dumps(dict(http_status=rows[0][1], code=rows[0][3], indexes=inv), indent=1))
            self.log(f"Part A rep{rep}: indexes={[ix['key'] for ix in inv['urls']]} longURL_index={has_longurl_index(inv)}")
            st.mongo("d.urls.deleteMany({});d.counters.deleteMany({});print('{}');")
            cur = 0
            for n in a.sizes:
                self.log(f"--- rep{rep} seeding to N={n}")
                t = time.time()
                seed_to(st, cur, n); cur = n
                self.log(f"    seeded+verified N={n} in {time.time()-t:.0f}s")
                for arm in order:
                    if arm == "index":
                        t = time.time(); make_index(st); self.log(f"    index built in {time.time()-t:.0f}s")
                    elif has_longurl_index(index_inventory(st)):
                        raise RuntimeError("none arm but longURL index exists")
                    self.c1_cell(st, rep, arm, n, None)
                    self.k6_cell(st, rep, arm, n, "C2", a.c2_rate, 0, a.c2_secs, fixtures)
                    if arm == "index":
                        drop_index(st)
                if n == a.d_n:
                    st.recreate_app("false")
                    for arm in order:
                        if arm == "index":
                            make_index(st)
                        self.k6_cell(st, rep, arm, n, "D0", 0, a.d_redirect, a.d_secs, fixtures)
                        self.k6_cell(st, rep, arm, n, "D10", 10, a.d_redirect, a.d_secs, fixtures)
                        if arm == "index":
                            drop_index(st)
                    st.recreate_app("true")
        finally:
            try:
                st.close()
                self.log(f"rep{rep} teardown done")
            except Exception as e:
                self.log(f"rep{rep} TEARDOWN FAILED: {e}")
                raise

    def environment(self, st):
        env = dict(utc=utc(), kernel=sh(["uname", "-srv"]).strip(), cpus=os.cpu_count(),
                   docker=sh(["docker", "version", "--format", "{{.Server.Version}}"]).strip(),
                   compose=sh(["docker", "compose", "version", "--short"]).strip(),
                   k6=sh([str(K6), "version"]).strip(), source_revision=sh(["git", "rev-parse", "HEAD"], cwd=ROOT).strip(),
                   source_dirty=bool(sh(["git", "status", "--porcelain"], cwd=ROOT).strip()),
                   harness_sha256={p.name: sh(["sha256sum", str(p)]).split()[0] for p in sorted(HERE.glob("*")) if p.is_file()},
                   args=vars(self.a), images={}, limits={}, app_settings={})
        for s, c in st.ids.items():
            env["images"][s] = json.loads(st.run(["docker", "inspect", "-f",
                                                  '{"image_id":"{{.Image}}","config_image":"{{.Config.Image}}"}', c]))
            env["limits"][s] = json.loads(st.run(["docker", "inspect", "-f",
                                                  '{"nano_cpus":{{.HostConfig.NanoCpus}},"memory_bytes":{{.HostConfig.Memory}}}', c]))
        for img in ("mongo:9.0.9", "redis:8.10.2-alpine"):
            env["images"][img] = st.run(["docker", "image", "inspect", "-f", "{{.Id}} {{json .RepoDigests}}", img])
        raw = json.loads(st.run(["docker", "inspect", "-f", "{{json .Config.Env}}", st.ids["app"]]))
        wanted = {"CACHE_ENABLED", "PUBLIC_BASE_URL", "TRUSTED_PROXY_IPS", "CREATE_RATE_PER_SECOND", "CREATE_RATE_BURST",
                  "REDIRECT_RATE_PER_SECOND", "REDIRECT_RATE_BURST", "REQUEST_TIMEOUT", "MONGO_TIMEOUT", "CACHE_TIMEOUT",
                  "STARTUP_TIMEOUT", "METRICS_LISTEN_ADDR"}
        env["app_settings"] = dict(l.split("=", 1) for l in raw if l.split("=", 1)[0] in wanted)
        env["mongo_command"] = st.run(["docker", "inspect", "-f", "{{json .Config.Cmd}}", st.ids["mongo"]])
        env["mongo_version"] = st.mongo_json("print(JSON.stringify({v:db.version()}));")
        (self.out / "environment.json").write_text(json.dumps(env, indent=1))

    def run(self):
        self.log(f"campaign start args={vars(self.a)}")
        failures = 0
        for rep in range(1, self.a.reps + 1):
            try:
                self.repetition(rep)
            except HostBusy as e:
                self.log(f"HOST BUSY, stopping campaign: {e}")
                failures += 1
                break
            except TimeoutError as e:
                self.log(f"DEADLINE: {e}"); failures += 1
                break
            except Exception as e:
                self.log(f"REP {rep} FAILED: {e}\n{traceback.format_exc()}")
                failures += 1
        self.log(f"campaign finished failures={failures}")
        return failures


# ------------------------------------------------------------------ selftest: can the harness detect wrong results?
def selftest(args):
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    res = {}
    def chk(name, cond, detail=""):
        res[name] = dict(ok=bool(cond), detail=str(detail)); print(("PASS " if cond else "FAIL ") + name, detail, flush=True)
    st = Stack(out, BASE / "work" / f"{out.name}-selftest")
    N = 1000
    try:
        st.start()
        rows = c1_run(st, "A", 1, 20)
        inv = index_inventory(st)
        chk("partA_one_link_via_http", rows[0][1] == 200 and rows[0][4], rows[0])
        chk("partA_no_longURL_index", not has_longurl_index(inv), [ix["key"] for ix in inv["urls"]])
        st.mongo("d.urls.deleteMany({});d.counters.deleteMany({});print('{}');")
        seed_to(st, 0, N)
        # seed shape vs seed.js shape
        shape = st.mongo_json("const x=d.urls.findOne({_id:L(7)});const y={_id:L(7),longURL:'https://example.com/benchmark/7/a%2Fb?x=1&x=2#section',createdAt:ISODate('2026-01-01T00:00:00Z')};"
                              "print(JSON.stringify({keys:Object.keys(x),same:x.longURL===y.longURL&&x.createdAt.getTime()===y.createdAt.getTime()&&String(x._id)===String(y._id),"
                              "types:d.urls.aggregate([{$match:{_id:L(7)}},{$project:{a:{$type:'$_id'},b:{$type:'$longURL'},c:{$type:'$createdAt'}}}]).toArray()[0],"
                              "ctype:d.counters.aggregate([{$project:{t:{$type:'$seq'}}}]).toArray()[0]}));")
        chk("seed_shape_matches_seed_js", shape["same"] and shape["keys"] == ["_id", "longURL", "createdAt"] and shape["types"]["a"] == "long"
            and shape["types"]["b"] == "string" and shape["types"]["c"] == "date" and shape["ctype"]["t"] == "long", shape)
        # dedupe: same URL twice gives same code, only one new doc -> proves unique URLs are needed
        same = lambda i: "https://example.com/longurl/dedupe/same"
        rr = c1_run(st, "dedupe", 3, 20, same)
        s1 = restore(st, N, "https://example.com/longurl/dedupe/")
        chk("duplicate_url_returns_same_code_one_doc", len({r[3] for r in rr}) == 1 and s1["new_count"] == 1, (rr[0][3], s1))
        # unique URLs: 20 requests -> 20 distinct codes, 20 docs, all ids > N; restore verifies count
        rr = c1_run(st, "uniq1", 20, 30)
        s2 = restore(st, N, "https://example.com/longurl/uniq1/")
        chk("unique_urls_unique_docs", len({r[3] for r in rr}) == 20 and s2["new_count"] == 20 and s2["distinct"] == 20 and s2["token_match"] == 20 and s2["min_id"] == N + 1, s2)
        chk("count_restored_after_cleanup", s2["count_after"] == N and s2["seq_after"] == N, s2)
        # restore() must detect a damaged collection
        st.mongo("d.urls.deleteOne({_id:L(3)});print('{}');")
        try:
            restore(st, N, None); detected = False
        except CleanupMismatch as e:
            detected = True; why = str(e)
        chk("cleanup_mismatch_is_detected", detected, why if detected else "not detected")
        st.mongo("d.urls.insertOne({_id:L(3),longURL:'https://example.com/benchmark/3/a%2Fb?x=1&x=2#section',createdAt:ISODate('2026-01-01T00:00:00Z')});print('{}');")
        restore(st, N, None)
        # token reuse detected
        camp = Campaign(argparse.Namespace(out=str(out / "camp"), max_seconds=600))
        camp.token(1, "none", 5, "C1")
        try:
            camp.token(1, "none", 5, "C1"); dup = False
        except RuntimeError:
            dup = True
        chk("token_reuse_is_detected", dup)
        # index presence
        ex0 = explain(st, N)
        chk("none_arm_collscan_all_docs", "COLLSCAN" in ex0["absent"]["chain"] and ex0["absent"]["docs"] == N, (ex0["absent"]["chain"], ex0["absent"]["docs"], ex0["absent"]["ms"]))
        make_index(st)
        ex1 = explain(st, N)
        inv = index_inventory(st)
        chk("index_arm_has_index_and_uses_it", has_longurl_index(inv) and "IXSCAN" in ex1["absent"]["chain"] and ex1["absent"]["docs"] == 0 and ex1["last"]["docs"] <= 1,
            (ex1["absent"]["chain"], ex1["absent"]["docs"], ex1["last"]["docs"]))
        drop_index(st)
        chk("index_dropped", not has_longurl_index(index_inventory(st)))
        # status counting: invalid URL -> 400 recorded, not counted as ok
        bad = c1_run(st, "bad", 3, 20, lambda i: "not a url")
        chk("c1_records_400_as_not_ok", all(r[1] == 400 and not r[4] for r in bad), [r[1] for r in bad])
        restore(st, N, None)
        # paused mongo: app must answer 503 (counted), harness records it
        st.run(["docker", "pause", st.ids["mongo"]])
        try:
            p503 = c1_run(st, "p503", 2, 30)
        finally:
            st.run(["docker", "unpause", st.ids["mongo"]])
        chk("c1_records_503_with_mongo_paused", all(r[1] == 503 for r in p503), [(r[1], round(r[2])) for r in p503])
        time.sleep(3); quiesce(st); restore(st, N, None)
        # k6 status recording: normal, mongo paused (503), closed port (status 0)
        fx = out / "fx.json"
        fx.write_text(json.dumps([dict(id=i, code=encode(i), destination=f"https://example.com/benchmark/{i}/a%2Fb?x=1&x=2#section") for i in range(1, 1001)]))
        cfg = dict(target=st.target, create_rate=5, redirect_rate=20, duration=5, token="kt1", vus=20, max_vus=50, timeout_ms=5000, fixtures=str(fx), fixtures_n=1000)
        s, rc = k6_run(st, out / "k6a", cfg, 60)
        chk("k6_normal_create_all_200_with_link", kv(s, "create_n") > 0 and kv(s, "create_ok") == kv(s, "create_n") == kv(s, "create_status_200") and kv(s, "create_invalid") == 0,
            dict(n=kv(s, "create_n"), ok=kv(s, "create_ok")))
        chk("k6_normal_redirect_all_308_valid", kv(s, "redirect_n") > 0 and kv(s, "redirect_ok") == kv(s, "redirect_n") == kv(s, "redirect_status_308"), dict(n=kv(s, "redirect_n")))
        restore(st, N, "https://example.com/longurl/kt1/")
        st.run(["docker", "pause", st.ids["mongo"]])
        try:
            cfg2 = dict(cfg, token="kt2", create_rate=4, redirect_rate=0, duration=6)
            s, rc = k6_run(st, out / "k6b", cfg2, 90)
        finally:
            st.run(["docker", "unpause", st.ids["mongo"]])
        chk("k6_counts_503_when_mongo_paused", kv(s, "create_n") > 0 and kv(s, "create_status_503") > 0 and kv(s, "create_ok") == 0,
            dict(n=kv(s, "create_n"), s503=kv(s, "create_status_503"), s0=kv(s, "create_status_0"), p50=kv(s, "create_lat", "med")))
        time.sleep(3); quiesce(st); restore(st, N, None)
        cfg3 = dict(cfg, target="http://127.0.0.1:1", token="kt3", create_rate=5, redirect_rate=0, duration=3)
        s, rc = k6_run(st, out / "k6c", cfg3, 60)
        chk("k6_counts_status0_as_other", kv(s, "create_n") > 0 and kv(s, "create_status_0") == kv(s, "create_n") and kv(s, "create_ok") == 0, dict(n=kv(s, "create_n")))
        restore(st, N, None)
        # k6 dropped_iterations visible per scenario: tiny VU pool with paused mongo
        st.run(["docker", "pause", st.ids["mongo"]])
        try:
            cfg4 = dict(cfg, token="kt4", create_rate=20, redirect_rate=0, duration=4, vus=2, max_vus=2)
            s, rc = k6_run(st, out / "k6d", cfg4, 90)
        finally:
            st.run(["docker", "unpause", st.ids["mongo"]])
        chk("k6_reports_dropped_iterations", kv(s, "dropped_iterations{scenario:create}") > 0, kv(s, "dropped_iterations{scenario:create}"))
        time.sleep(3); quiesce(st); restore(st, N, None)
    finally:
        st.close()
        (out / "selftest.json").write_text(json.dumps(res, indent=1))
    return 0 if all(v["ok"] for v in res.values()) else 1


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--out", required=True)
    r.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 100000, 1000000, 3000000])
    r.add_argument("--reps", type=int, default=3)
    r.add_argument("--c1-max", type=int, default=200)
    r.add_argument("--c1-secs", type=float, default=60)
    r.add_argument("--c2-rate", type=int, default=10)
    r.add_argument("--c2-secs", type=int, default=30)
    r.add_argument("--d-n", type=int, default=1000000)
    r.add_argument("--d-redirect", type=int, default=500)
    r.add_argument("--d-secs", type=int, default=30)
    r.add_argument("--max-seconds", type=int, default=10800)
    s = sub.add_parser("selftest")
    s.add_argument("--out", required=True)
    args = ap.parse_args()
    args.out = str(Path(args.out).resolve())
    def term(*_):
        raise KeyboardInterrupt("SIGTERM")
    signal.signal(signal.SIGTERM, term)
    if args.cmd == "selftest":
        return selftest(args)
    return 1 if Campaign(args).run() else 0


if __name__ == "__main__":
    sys.exit(main())
