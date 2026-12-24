# Performance log

Machine: <CPU, RAM>, Windows + WSL2 Ubuntu, Postgres 16 in WSL, app on Windows
Setup: 1 uvicorn process (no --reload), pool max_size=10, 200 customers, 200 merchants,
load generator on the same machine as the server.

## Day 7 baseline (before any optimisation)

| Scenario  | Conc. | Req/sec | p50 | p95 | p99 | max | Notes |
|-----------|-------|---------|-----|-----|-----|-----|-------|
| spread    | 50  | 76.7  | 414 ms | 2,047 ms | 3,404 ms | 8,139 ms | 2000 transfers, all 201 |
| hot       | 50  | 62.1  | 378 ms | 2,788 ms | 5,109 ms | 10,300 ms | run 1 |
| hot       | 50  | 36.9  | 724 ms | 4,479 ms | 7,107 ms | 12,862 ms | run 2, same config as run 1 |
| lifecycle | 50  | 38.3 (12.8 payments/s) | 878 ms | 3,739 ms | 5,874 ms | 11,092 ms | 700 payments x 3 requests |

Correctness: ledger and Holds invariants held after every run, zero failed requests.

## Concurrency experiment (hot account)

| Concurrency | Req/sec | p50 | p95 | p99 |
|---|---|---|---|---|
| 10  | 128.9 | 41.8 ms | 232 ms | 374 ms |
| 50  | 36.9 - 62.1 (two runs) | 378 - 724 ms | 2,788 - 4,479 ms | 5,109 - 7,107 ms |
| 100 | 82.5 | 782 ms | 3,773 ms | 5,816 ms |

## What I observed
- Concurrency 10 (= pool size) gave the best throughput and by far the best latency.
  Going to 50 cut throughput 2-3.5x and made p99 14-19x worse.
- spread was NOT dramatically faster than hot, so the hot-row lock is not
  clearly the dominant bottleneck.
- Run-to-run variance is large (hot/50: 62 vs 37 req/s). Single runs are not
  reliable; use the median of 3+ runs from now on.
- pg_stat_activity screenshot (taken while idle): 10 idle connections = pool size.
  Needs re-capture during a load run.

## Hypotheses to test next
1. Connection pool (10) + thread pool oversubscription causes queueing.
2. Hot-row lock serializes work on a single merchant.
3. Holds account is a shared hot row for every authorize/capture/void.
4. Commit disk-sync time and WSL<->Windows networking add fixed latency per request.
5. Load generator and server compete for CPU on one machine.

## Experiment plan (Day 8)
- spread at concurrency 10, 50 (compare with hot at the same levels)
- pool max_size 10 vs 20 vs 40 at concurrency 50
- pg_stat_activity sampled 5x DURING a hot run
- 3 runs per configuration, record the median