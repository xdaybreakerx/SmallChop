# Deviations and interpretations (retest)

PROTOCOL-RETEST.md is unchanged (sha256 17f42ab26fbf85c8ef44dedb9c638a33d92a6f1e2a586823fdef8c686800a6bb).
Items 1-9 were decided BEFORE the measured runs; pilots under pilot/ are not evidence.

1. Gate: the fix clone's `scripts/check-dependencies.py` ran unmodified and reported PASS (dependency-check.json). Its image
   `smallchop-local-dependency-check-app` did not exist before and is removed at the end.
2. Base arm uses the existing clean clone (da502b9), fix arm a new clone from the bundle (de46532, detached). Each (repetition, arm) has its own
   fresh Compose stack and volume (the protocol says "one fresh stack and volume per repetition and arm"); order base,fix / fix,base / base,fix.
   Both arms share the project name, so the image tag `smallchop-local-benchmark-longurl-app` is rebuilt (`up --build`) from the arm's clone for every stack.
   Image ID and source revision are recorded per stack (images.jsonl) and the run aborts if a base and a fix image ID are ever equal.
   Image IDs differ between stacks of the same arm (rebuilds are not byte-identical) but never between arms.
3. Parts A-D never create or drop an index. The harness only deleteMany()s documents (keeps indexes). Part A records the inventory after app start
   on the empty database (before any request) and again after one HTTP create. Per-cell inventory is taken before and after the load window; a cell is
   invalid on any inventory other than `_id` only (base) or `_id` + plain ascending `longURL` (fix); the counters collection must have only `_id`.
4. Because the fix creates the index on the empty database at startup, seeding to N is done with the index in place for the fix arm (seeding cost is not compared).
5. Cells within a stack: N ascending, C1, C2, and at N=1,000,000 the app container is recreated with the cache off for D0 and D10, then back on
   (as in the original campaign, DEVIATIONS.md item 6). The fix app's startup index call is a no-op then. Inventories are checked in D cells too.
6. Part D rows: D0-redirect, D10-redirect, D10-create (as before).
7. Criteria interpretation (analyze.py): 1 uses part A (fix) plus explain(absent) = IXSCAN with docsExamined 0 in each fix C1 cell; 3 is evaluated per repetition
   (fix: zero 503 in all five C2 cells; base: at least one 503 in its C2 cell at N=1M); 4 and 5 use medians over repetitions as declared; 5 passes if
   (D10 p99 - D0 p99) <= max(20% of D0 p99, 0.25 ms). A valid-cells-only (declared) and an all-cells sensitivity evaluation are both printed.
8. Part E: one fresh stack per repetition (only mongo and redis started, app image built but the app never started, so the longURL index never exists),
   N=3,000,000 seeded server-side, index absence verified. The app container is removed before each stage (`compose rm -sf app`) so only the new container can
   answer /livez; the first 200 counted is the first one timestamped at or after the new container's StartedAt. E2 polling: one long-lived mongosh loop inside the
   Mongo container (200 ms interval for the first 20 s, then 1 s, 60 s total) records $currentOp (createIndexes / index build) and listIndexes with timestamps;
   /livez is polled every 100 ms from the host. The single creation and single redirect are sent right after the first /livez 200. The created document is then removed
   before E3. E1-E3 follow the protocol sequence; the image is built before E1, outside the measured start. No warm-up read in part E.
9. The earlier harness self-test was dropped (it relied on creating indexes). Unchanged helpers (k6 handling, restore, seeding) were self-tested in the original
   campaign; this harness was checked by pilots: pilot/run1 (including a PILOT-ONLY injected index in the first base stack, proving an unexpected index invalidates
   cells) and pilot/parte.

Pilot-found harness fixes before freeze: getIndexes on a not-yet-existing collection (twice: mongosh promises escape try/catch); first 200 taken from the previous app
container (negative start time) -> old container removed first and first 200 filtered by StartedAt; E2 classification rewritten (listIndexes also lists an in-progress
index, so completion is judged from currentOp plus the final inventory). Failed pilot runs are kept as pilot/*-failed*.
