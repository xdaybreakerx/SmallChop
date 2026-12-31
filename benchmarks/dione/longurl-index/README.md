# What did the missing `longURL` index cost?

Before saving a link, the app checks whether the URL already exists. Until [#63](https://github.com/xdaybreakerx/SmallChop/issues/63), that lookup had no index, so every new URL read the whole collection. **At 1,000,000 links, 97% of requests at 10 creates/s returned 503. With the index, none did.**

The earlier benchmarks could not show this because they only sent redirects.

## Results

Both versions ran in the same session: `da502b9` without the index and `de46532` with it. Values are medians of three runs.

| Links | One client, p50 before → after | 503s at 10 creates/s, before → after |
| ---: | ---: | ---: |
| 1,000 | 0.60 → 0.41 ms | 0% → 0% |
| 10,000 | 1.89 → 0.40 ms | 0% → 0% |
| 100,000 | 14.5 → 0.38 ms | 0% → 0% |
| 1,000,000 | 130 → 0.47 ms | 97% → 0% |
| 3,000,000 | 482 → 0.42 ms | 100% → 0% |

One client sending requests in sequence never got a 503. The failures came from overlapping scans, which used up MongoDB's one CPU until requests hit the 2s `MONGO_TIMEOUT`.

**Redirects slowed down too.** With 1,000,000 links, the cache off and 500 redirects/s, adding 10 creates/s changed redirect p99 as follows:

| Version | No creates | 10 creates/s |
| --- | ---: | ---: |
| Before | 0.53 ms | 971 ms |
| After | 0.54 ms | 0.53 ms |

k6 also dropped 4–5% of redirects in the "before" runs with creates. The effect with Redis on was not tested.

## Existing databases

The app builds the index at startup. With 3,000,000 links and no index, it began serving 3.2–3.5s after the container started, and the index was in place.

With `STARTUP_TIMEOUT=1s`, the app logged one warning and served without the index. **MongoDB aborted the unfinished build.** Creating a link then took 1.2–1.4s, while a redirect took 7–12 ms. Restarting with the default 10s built the index. All three repetitions behaved the same way. See [the `longURL` index](../../../OPERATIONS.md#the-longurl-index) for what to do if this happens.

## Method

1. **Confirm the problem.** Compare the unmodified app with and without an index added by hand to the test database. All four criteria held.
2. **Retest the fix.** Compare the two app versions, each with only the indexes it creates itself. All five criteria held.

The criteria and workloads were written down before measuring. All 78 rows in each session were valid, and no run was repeated because of its result.

| Session | Protocol | Decisions and deviations | Data |
| --- | --- | --- | --- |
| Confirmation | [Protocol](confirmation/tools/PROTOCOL.md) | [Notes](confirmation/tools/DEVIATIONS.md) | [Points](confirmation/points.csv) |
| Retest | [Protocol](retest/tools/PROTOCOL.md) | [Notes](retest/tools/DEVIATIONS.md) | [Points](retest/points.csv), [startup](retest/startup.json) |

In the CSVs, `C1` is one client in sequence, `C2` is 10 creates/s, and `D0` and `D10` are redirects with 0 and 10 creates/s. For redirect rows, `ok_200` counts correct 308 responses.

## Limits

- The services and load generator shared one eight-vCPU VM, and each service was limited to one CPU. The runs lasted at most 60 seconds.
- The results show how creation scales with collection size here, not production capacity. The size at which 503s begin depends on the hardware, timeout and request rate.
- Every created URL was new. URLs that already exist were not timed.
- The index adds storage and write work. Neither was measured separately.

The tools are kept as they ran. They expect the directory layout in the header of each `bench.py`, plus k6 2.3.0. The notes mention pilot runs and raw files that are not published here.
