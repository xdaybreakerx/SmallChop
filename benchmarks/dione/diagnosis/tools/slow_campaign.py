#!/usr/bin/env python3
"""Part B order and calibration. Usage: slow_campaign.py ROOT"""
import json, os, subprocess, sys, time
from pathlib import Path

root = Path(sys.argv[1]).resolve()
results = root / "slow"
results.mkdir()
log = (results / "campaign.log").open("w", buffering=1)


def run(name, checkout, cell, rate, mode, seconds=30):
    log.write(f"{time.strftime('%FT%TZ', time.gmtime())} START {name} rate={rate}\n")
    with (results / (name + ".out")).open("w") as out:
        code = subprocess.run(["timeout", "-s", "INT", "-k", "60", "600", sys.executable, "-B", str(root / "tools/slow.py"), str(root),
                               str(root / checkout), cell, str(rate), mode, str(results / name), str(seconds)],
                              env=dict(os.environ, TMPDIR=str(root / "tmp")), stdout=out, stderr=subprocess.STDOUT).returncode
    log.write(f"END {name} exit={code}\n")
    time.sleep(5)


run("00.calibrate", "diag", "calibrate", -1, "blocking", 10)
c = json.loads((results / "00.calibrate/slow.json").read_text())
per_request = c["sink_bytes_total"] / c["handler"]["count"]
slow = round(0.5 * 1000 * per_request)
(results / "calibration.json").write_text(json.dumps(dict(bytes_per_request=per_request, slow_rate=slow)))
CELLS = [("normal", "diag", -1, "blocking"), ("slow", "diag", slow, "blocking"),
         ("slow-nb", "diag", slow, "non-blocking"), ("sample-slow", "sample-diag", slow, "blocking")]
sequence = 0
for rep in (1, 2, 3):
    shift = rep - 1
    for cell, checkout, rate, mode in CELLS[shift:] + CELLS[:shift]:
        sequence += 1
        run(f"{sequence:02d}.{cell}.rep{rep}", checkout, cell, rate, mode)
for rep in (1, 2):
    for cell, mode in (("stall", "blocking"), ("stall-nb", "non-blocking"))[::1 if rep == 1 else -1]:
        sequence += 1
        run(f"{sequence:02d}.{cell}.rep{rep}", "diag", cell, 0, mode)
(results / "DONE").write_text("ok\n")
