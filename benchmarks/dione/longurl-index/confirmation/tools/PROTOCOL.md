# Link creation without a longURL index: confirmation protocol

Declared before any measurement. Do not edit after the first measured run; record deviations in DEVIATIONS.md.

## Question
Does POST /shorten slow down as the `urls` collection grows because `SaveURL` looks up `longURL` with no index?

Revision: da502b92cfe811b33ea917f9d795e63cf1052cfb (SmallChop main), clean and unmodified.
This stage confirms or rejects the problem. It contains no product change. The index arm is an experimental control
created directly in the disposable database.

## Setup
Host Dione (8 vCPU, shared with k6). Repository benchmark Compose files, direct Go ingress, 1 CPU per service, app 512 MiB,
Mongo 1 GiB with 0.25 GiB WiredTiger cache, Redis 256 MiB, k6 2.3.0. App timeouts at defaults (Mongo 2 s, request 3 s).
CREATE and REDIRECT rate limits raised so the limiter never rejects; record values. CACHE_ENABLED=false for part D, true otherwise.
Compose project `smallchop-local-benchmark-longurl`. One fresh stack and volume per repetition, three repetitions.

## Data
Sizes N, ascending within a repetition: 1,000; 10,000; 100,000; 1,000,000; 3,000,000. Documents match benchmarks/seed.js in shape
(`https://example.com/benchmark/{n}/a%2Fb?x=1&x=2#section`), integer `_id` 1..N, `url_counter` set to N.
After every cell delete documents with `_id` > N, reset the counter to N and verify the count, so cells at one N start equal.
Before each measured cell, warm with one full collection read (both arms).

## Arms (paired at every N)
- none: indexes exactly as the application leaves them.
- index: plain ascending index on `longURL`, created before the cell and dropped after it.
Order: repetitions 1 and 3 run none then index; repetition 2 runs index then none.

## Measurements
A. Index inventory. Start the app on an empty database, create one link through HTTP, list indexes. Do this before any seeding.
B. Mechanism. `explain("executionStats")` for `find({longURL: X}).limit(1)` with X absent and with X the last document. Record stage,
   docsExamined, executionTimeMillis. Record serverStatus metrics.queryExecutor deltas around part C1.
C1. Unloaded latency. One client, sequential POST /shorten with URLs never seen before, 200 requests or 60 s, whichever ends first.
C2. Offered load. k6 constant arrival at 10 creates/s for 30 s, unique new URLs, enough VUs for 3 s requests.
    (10/s equals five clients at the default limit of 2/s each.) Record p50/p95/p99 over all responses, status counts and drops.
D. Interference, N = 1,000,000 only. Cache disabled, k6 500 redirects/s for 30 s over 1,000 known links, with 0 and with 10 creates/s, both arms.
Record CPU for each container, host idle, restarts, and app dependency-failure counters.

## Validity
A cell is valid if every 200 response contains a short link, statuses are only 200 or 503, there are no container restarts, host idle is
at least 10 %, and the document count matches after cleanup. Dropped iterations and 503s are outcomes, not exclusions. Keep invalid cells and
say why. Do not rerun a valid cell because of its result.

## Decision (declared)
CONFIRMED only if all hold:
1. Part A shows no index on `longURL`.
2. Arm none reports COLLSCAN with docsExamined = N for an absent URL at every N.
3. Arm none C1 p50 at N = 100,000 is at least 5x that at N = 1,000 in every repetition.
4. Arm index examines at most 1 document, and its C1 p50 at N = 1,000,000 is at most 2x that at N = 1,000 in every repetition.
If 1-3 hold and 4 fails: confirmed scan, cause of the latency not isolated. Otherwise NOT CONFIRMED.
Secondary, reported without affecting the decision: smallest tested N with any 503 in C1 or C2; part D differences.

## Limits
Short runs on one shared VM. They describe scaling with collection size in this setup, not production capacity.
