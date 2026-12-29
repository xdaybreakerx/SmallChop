#!/usr/bin/env python3
"""Part B order, pilot and calibration. Usage: diag_campaign.py ROOT"""
import json, os, subprocess, sys, time
from pathlib import Path

root = Path(sys.argv[1]).resolve()
results = root / "diag"
results.mkdir()
log = (results / "campaign.log").open("w", buffering=1)


def run(name, rate, driver, mode, redis, rps, seconds=30, mongo=0):
    log.write(f"{time.strftime('%FT%TZ', time.gmtime())} START {name} sink={rate} rps={rps}\n")
    with (results / (name + ".out")).open("w") as out:
        code = subprocess.run(["timeout", "-s", "INT", "-k", "60", "420", sys.executable, "-B", str(root / "tools/diag.py"), str(root),
                               str(results / name), str(rate), driver, mode, redis, str(rps), str(seconds), str(mongo)],
                              env=dict(os.environ, TMPDIR=str(root / "tmp")), stdout=out, stderr=subprocess.STDOUT).returncode
    log.write(f"END {name} exit={code}\n")
    time.sleep(5)


def load(name):
    return json.loads((results / name / "diag.json").read_text())


run("00.cal-up", -1, "sink", "non-blocking", "up", 1000, 10)
run("00.cal-down", -1, "sink", "non-blocking", "down", 1000, 10)
pilot, outage_rps = load("00.cal-down"), 1000
if pilot["transport_errors"] + pilot["server_errors"] + pilot["dropped"]:
    outage_rps = 500
    run("00.cal-down500", -1, "sink", "non-blocking", "down", 500, 10)
    pilot = load("00.cal-down500")
up = load("00.cal-up")
slow = {state: round(0.5 * r["delivered"]["bytes"] / 10) for state, r in (("up", up), ("down", pilot))}
(results / "calibration.json").write_text(json.dumps(dict(outage_rps=outage_rps, slow_bytes_per_second=slow)))
CELLS = [("up-healthy", -1, "sink", "non-blocking", "up", 1000), ("up-slow", slow["up"], "sink", "non-blocking", "up", 1000),
         ("up-stall", 0, "sink", "non-blocking", "up", 1000), ("down-healthy", -1, "sink", "non-blocking", "down", outage_rps),
         ("down-slow", slow["down"], "sink", "non-blocking", "down", outage_rps), ("down-stall", 0, "sink", "non-blocking", "down", outage_rps),
         ("down-jsonfile", -1, "compose", "non-blocking", "down", outage_rps)]
sequence = 0
for rep in (1, 2):
    for name, rate, driver, mode, redis, rps in (CELLS if rep == 1 else CELLS[::-1]):
        sequence += 1
        run(f"{sequence:02d}.{name}.rep{rep}", rate, driver, mode, redis, rps, mongo=int(rep == 1))
run("15.down-stall-blocking.rep1", 0, "sink", "blocking", "down", outage_rps)
(results / "DONE").write_text("ok\n")
