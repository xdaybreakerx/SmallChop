#!/usr/bin/env python3
"""Part A: serial interleaved attribution campaign. Usage: campaign.py ROOT [smoke]"""
import json, os, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
import logstats

root = Path(sys.argv[1]).resolve()
smoke = len(sys.argv) > 2
results = root / ("smoke" if smoke else "results")
results.mkdir()
log = (results / "campaign.log").open("w", buffering=1)
CONFIGS = ["base", "noid", "idonly", "nolog", "discard", "cand", "sample", "cand-rot", "cand-nb"]
OVERRIDES = {"cand-rot": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
             "cand-nb": {"driver": "json-file", "options": {"mode": "non-blocking", "max-buffer-size": "4m"}}}
for name, logging in OVERRIDES.items():
    (root / f"{name}.yml").write_text(json.dumps({"services": {"app": {"logging": logging}}}))


def say(text):
    log.write(f"{datetime.now(timezone.utc).isoformat()} {text}\n")


def expected_lines(config, n):
    if config in ("base", "noid", "idonly", "nolog", "discard"):
        return lambda got: got == 0
    if config == "cand":
        return lambda got: got == n
    if config == "sample":
        return lambda got: .009 * n <= got <= .011 * n
    return lambda got: True


def judge(config, directory):
    reasons = []
    try:
        suite = json.loads((directory / "suite.json").read_text())
        m = suite["measurements"][0]
        d = directory / m["directory"]
        logstats.reduce(d)
        for extra in directory.glob("*-warmup"):
            (extra / "app.log").unlink(missing_ok=True)
        host = json.loads((d / "host.json").read_text())
        stats = json.loads((d / "logstats.json").read_text())
        ticks = [b - a for a, b in zip(host["before"]["proc_stat"], host["after"]["proc_stat"])]
        total = sum(ticks[:8])
        reasons += m["reasons"]
        if ticks[3] / total < .10 or ticks[7] / total > .01:
            reasons.append("host-limited")
        if any("Insufficient VUs" in p.read_text() for p in directory.glob("*/console.log")):
            reasons.append("k6 insufficient-VU warning")
        n = m["requests"]
        if not expected_lines(config, n)(stats["request_log_lines"]):
            reasons.append(f"completion lines {stats['request_log_lines']} for {n} requests")
        if config not in ("base", "noid", "idonly"):
            def counter(path):
                return sum(float(l.split()[-1]) for l in path.read_text().splitlines()
                           if l.startswith('smallchop_http_requests_total{') and 'route="/r/{code}"' in l)
            delta = counter(d / "metrics-after.prom") - counter(d / "metrics-before.prom")
            if delta != n:
                reasons.append(f"metric delta {delta} for {n} requests")
    except (OSError, IndexError, KeyError, ValueError) as error:
        reasons.append(f"no measurement: {error!r}")
    (directory / "judgement.json").write_text(json.dumps(dict(qualified=not reasons, reasons=reasons)))
    return not reasons


sequence = 0


def point(config, rate, rep):
    global sequence
    sequence += 1
    name = f"{sequence:02d}.{config}.r{rate}.rep{rep}"
    say(f"START {name}")
    checkout = root / ("cand" if config.startswith("cand") else config)
    env = dict(os.environ, TMPDIR=str(root / "tmp"), PYTHONDONTWRITEBYTECODE="1")
    if config in OVERRIDES:
        env["DIONE39_OVERRIDE"] = str(root / f"{config}.yml")
    with (results / (name + ".out")).open("w") as out:
        code = subprocess.run(["timeout", "-s", "INT", "-k", "60", "600", sys.executable, "-B", str(root / "tools/point.py"), str(checkout),
            "--k6", str(root / "k6/k6"), "--ingress", "direct", "--mode", "mongo-redis",
            "--rates", str(rate), "--vus", "10" if smoke else "1000", "--duration", "5" if smoke else "30",
            "--warmup", "2" if smoke else "5", "--repetitions", "1", "--dataset", "1000", "--timeout-ms", "3000",
            "--project", f"smallchop-local-benchmark-dione39-{config.split('-')[0]}", "--output", str(results / name)],
            env=env, stdout=out, stderr=subprocess.STDOUT).returncode
    ok = judge(config, results / name)
    say(f"END {name} exit={code} qualified={ok}")
    os.sync()
    time.sleep(3 if smoke else 10)
    return ok


counts = {}
RATES = [200] if smoke else [8000, 11000]
for rep in ([1] if smoke else [1, 2, 3]):
    for index, rate in enumerate(RATES):
        shift = (3 * (rep - 1) + 4 * index) % len(CONFIGS)
        order = CONFIGS[shift:] + CONFIGS[:shift]
        if (rep + index) % 2 == 0:
            order.reverse()
        for config in order:
            counts[config, rate] = counts.get((config, rate), 0) + point(config, rate, rep)
if not smoke:
    for rate in RATES:
        for config in CONFIGS:
            for rep in (4, 5):
                if 0 < counts[config, rate] < 3:
                    counts[config, rate] += point(config, rate, rep)
(results / "DONE").write_text("ok\n")
say("DONE")
