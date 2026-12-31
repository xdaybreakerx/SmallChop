# longURL index retest protocol (#63)

Declared before any retest measurement. Do not edit after the first measured run; record deviations in DEVIATIONS-RETEST.md.

Base: da502b92cfe811b33ea917f9d795e63cf1052cfb. Fix: de46532fbb6cc3bd18c868d362966e96de3ae377 (local, unpushed; git bundle).
Clean, unmodified builds. Setup, limits, data sizes, workloads (C1, C2, D), warm-up, cleanup and validity rules are those of PROTOCOL.md and
items 2-12 of DEVIATIONS.md, except as stated here.

## Gate
Run the fix's scripts/check-dependencies.py unmodified. If it does not report PASS, stop and report. Do no measurements.

## Arms
base and fix, each with whatever indexes its own application leaves. The harness never creates or drops an index in parts A-D.
One fresh stack and volume per repetition and arm. Three repetitions. Order: base, fix / fix, base / base, fix.
Part A in every arm records the indexes after the app starts on an empty database.
The database is emptied with deleteMany, which keeps indexes, before seeding. Seeding cost is not compared.
Index inventory is recorded at every N: base must have only `_id`; fix must have `_id` and `longURL`. Otherwise the cell is invalid.

## Part E: existing database, N = 3,000,000, fix only, separate stack, exploratory
E1. Seed with the longURL index absent. Recreate the app with the default STARTUP_TIMEOUT (10 s). Record time from container start to first
    200 from /livez, the final index inventory and any warning.
E2. Drop the index. Recreate the app with STARTUP_TIMEOUT=1s. Record whether it serves, the warning and its reason, and, by polling
    currentOp and getIndexes for 60 s, whether the server-side build continues or is aborted. Send one creation and one redirect.
E3. Recreate the app with the default timeout. Record whether the index is present afterwards.
Repeat E1-E3 three times.

## Decision (declared)
FIXED only if all hold in every repetition:
1. The fix has the longURL index on a fresh database, and explain for an absent URL examines 0 documents at every N.
2. Fix C1 p50 at N = 1,000,000 is at most 2x its own p50 at N = 1,000.
3. Fix returns no 503 in C2 at any N, while base returns 503s in C2 at N = 1,000,000.
4. No small-collection regression: median fix C1 p50 at N = 1,000 is not higher than base by both more than 10 % and more than 0.10 ms.
5. In part D with 10 creates/s, median fix redirect p99 is within 20 % or 0.25 ms of its own p99 with no creates.
Part E is reported as observed. If E1 does not leave the index in place, existing databases are not covered and that must be stated.
