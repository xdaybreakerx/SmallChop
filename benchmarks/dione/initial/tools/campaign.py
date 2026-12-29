#!/usr/bin/env python3
"""Serial alternating campaign. Usage: campaign.py ROOT [smoke]"""
import gzip, json, os, shutil, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path

root = Path(sys.argv[1]).resolve()
smoke = len(sys.argv) > 2
results = root / ("smoke" if smoke else "results")
results.mkdir()
env = dict(os.environ, TMPDIR=str(root / "tmp"), PYTHONDONTWRITEBYTECODE="1")
RATES = [50] if smoke else [1000, 5000, 8000, 11000]
log = (results / "campaign.log").open("w", buffering=1)


def say(text):
    log.write(f"{datetime.now(timezone.utc).isoformat()} {text}\n")


def others():
    out = subprocess.check_output(["docker", "ps", "--format", "{{.Names}} {{.Status}}"], text=True)
    return "; ".join(out.split("\n")).strip("; ")


def qualified(point_dir):
    try:
        suite = json.loads((point_dir / "suite.json").read_text())
        m = suite["measurements"][0]
        h = json.loads((point_dir / m["directory"] / "host.json").read_text())
        d = [b - a for a, b in zip(h["before"]["proc_stat"], h["after"]["proc_stat"])]
        total = sum(d[:8])
        vus = any("Insufficient VUs" in p.read_text() for p in point_dir.glob("*/console.log"))
        return m["qualified"] and d[3] / total >= .10 and d[7] / total <= .01 and not vus
    except (OSError, IndexError, KeyError, ValueError):
        return False


sequence = 0


def point(rev, rate, rep):
    global sequence
    sequence += 1
    name = f"{sequence:02d}-{rev}-r{rate}-rep{rep}"
    say(f"START {name}; containers: {others()}")
    with (results / (name + ".out")).open("w") as out:
        code = subprocess.run([sys.executable, "-B", str(root / "tools/point.py"), str(root / rev),
            "--k6", str(root / "k6/k6"), "--ingress", "direct", "--mode", "mongo-redis",
            "--rates", str(rate), "--vus", "10" if smoke else "1000", "--duration", "5" if smoke else "30",
            "--warmup", "2" if smoke else "5", "--repetitions", "1", "--dataset", "1000", "--timeout-ms", "3000",
            "--project", f"smallchop-local-benchmark-dione38-{rev}", "--output", str(results / name)],
            env=env, stdout=out, stderr=subprocess.STDOUT).returncode
    for path in (results / name).rglob("*.log"):
        if path.name in ("app.log", "lifecycle.log"):
            with path.open("rb") as src, gzip.open(str(path) + ".gz", "wb", compresslevel=3) as dst:
                shutil.copyfileobj(src, dst)
            path.unlink()
    ok = qualified(results / name)
    say(f"END {name} exit={code} qualified={ok}")
    os.sync()
    time.sleep(3 if smoke else 15)
    return ok


counts = {}
for rep in ([1] if smoke else [1, 2, 3]):
    for index, rate in enumerate(RATES):
        order = ["base", "cand"] if (rep + index) % 2 else ["cand", "base"]
        for rev in order:
            counts[rev, rate] = counts.get((rev, rate), 0) + point(rev, rate, rep)
if not smoke:
    for index, rate in enumerate(RATES):
        for rep in (4, 5):
            if any(0 < counts[r, rate] < 3 for r in ("base", "cand")):
                for rev in (["base", "cand"] if (rep + index) % 2 else ["cand", "base"]):
                    counts[rev, rate] += point(rev, rate, rep)
say(f"DONE containers: {others()}")
(results / "DONE").write_text("ok\n")
