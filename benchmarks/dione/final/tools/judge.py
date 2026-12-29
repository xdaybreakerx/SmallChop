"""Qualification of one campaign point, per PROTOCOL.md."""
import gzip, json, math

ROUTE = 'smallchop_http_requests_total{method="GET",route="/r/{code}",status_class="3xx"}'
WANT_LOG = {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3", "mode": "non-blocking", "max-buffer-size": "4m"}}


def counter(path):
    return sum(float(l.split()[-1]) for l in path.read_text().splitlines() if l.startswith(ROUTE))


def judge(point, rev):
    reasons, info = [], {}
    try:
        suite = json.loads((point / "suite.json").read_text())
        m = suite["measurements"][0]
        d = point / m["directory"]
        host = json.loads((d / "host.json").read_text())
        reasons += m["reasons"]
        ticks = [b - a for a, b in zip(host["before"]["proc_stat"], host["after"]["proc_stat"])]
        if ticks[3] / sum(ticks[:8]) < .10 or ticks[7] / sum(ticks[:8]) > .01:
            reasons.append("host-limited")
        if any("Insufficient VUs" in f.read_text() for f in point.glob("*/console.log")):
            reasons.append("k6 insufficient-VU warning")
        start, end = host["start"][:26], host["end"][:26]
        done = bad = 0
        with gzip.open(d / "app.log.gz", "rt", errors="replace") as f:
            for line in f:
                stamp, _, body = line.partition(" ")
                if start <= stamp[:26] <= end:
                    done += '"http request completed"' in body
                    bad += '"level":"WARN"' in body or '"level":"ERROR"' in body
        n = m["requests"]
        info = dict(completion_lines=done, warn_error_lines=bad, log_config=json.loads(host["log_config"]))
        if rev == "cand":
            if abs(done - .01 * n) > 5 * math.sqrt(n * .01 * .99):
                reasons.append(f"sampled lines {done} for {n} requests")
            if bad:
                reasons.append(f"{bad} WARN/ERROR lines")
            delta = counter(d / "metrics-after.prom") - counter(d / "metrics-before.prom")
            info["metric_delta"] = delta
            if delta != n:
                reasons.append(f"metric delta {delta} for {n}")
            if info["log_config"] != WANT_LOG:
                reasons.append(f"unexpected log config {info['log_config']}")
        elif done:
            reasons.append(f"{done} completion lines in baseline")
    except (OSError, IndexError, KeyError, ValueError) as error:
        reasons.append(f"no measurement: {error!r}")
    return dict(qualified=not reasons, reasons=reasons, **info)
