# Benchmarks

Two different things are called "benchmarks" in this project; only the first is in this
document.

1. **Platform benchmarks** (this page): cost of the orchestration, persistence, security and
   HTTP layers. Reproduce with `python scripts/bench_platform.py [--quick]`.
2. **Optimization-quality benchmarks** (does TPE beat random on which landscape, at what
   budget): owned by the analytics track and **not measured in this branch**. Do not infer
   anything about search quality from the numbers below.

## Measurement conditions - read before quoting any number

- Run with `--quick` on a **shared 2-vCPU Azure VM** (Linux 7.0.0-1020-azure, Python 3.12.3)
  that was concurrently running other builds and test suites (load average 5-10). Absolute
  numbers are therefore pessimistic and noisy; treat them as orders of magnitude and as
  *relative* comparisons within one run.
- PostgreSQL 16.2 (`pgserver` wheel) and Redis (`redislite`) run **on the same host** over
  loopback/unix sockets: no network latency, no replication, no TLS, default tuning.
- Single run, no repetitions or confidence intervals. Sample sizes: 150 DB operations, 20 000
  rate-limit checks, 200 HTTP requests per endpoint.
- The simulated RAG is the workload; "trial" cost reflects the simulation, not a real RAG
  system.

## Results (`--quick`, one run)

### Persistence: job store and audit log (150 ops, sequential)

| Operation | SQLite ops/s | p50 / p95 ms | PostgreSQL 16 ops/s | p50 / p95 ms |
|---|---|---|---|---|
| `submit` job (idempotency lookup + insert) | 145 | 6.2 / 9.3 | 181 | 5.2 / 7.3 |
| `claim` + `succeed` (limit check, lease, finish) | 82 | 11.0 / 17.5 | 73 | 13.2 / 16.9 |
| audit `record` (hash-chain append) | 214 | 4.2 / 8.3 | 182 | 5.2 / 7.3 |
| audit `verify` of 150 events | 7.9 ms total | | 9.0 ms total | |

Reading: both are bounded by commit latency, not CPU. One job costs roughly 20 ms of
bookkeeping versus the seconds a study takes. PostgreSQL is not faster than SQLite for this
sequential single-writer load; its value is concurrent writers and shared storage.

### Rate limiting (20 000 decisions)

| Limiter | decisions/s | p50 / p95 ms |
|---|---|---|
| local token bucket | ~336 000 | 0.002 / 0.003 |
| Redis fixed window (loopback) | ~4 300 | 0.21 / 0.33 |

A real network round trip to Redis will add to the Redis figure; every request pays it when the
shared limiter is on.

### HTTP pipeline (real uvicorn process, sequential client, 200 requests)

| Endpoint | auth off p50 / p95 ms | auth on (key lookup + RBAC + tenant + audit hooks) p50 / p95 ms |
|---|---|---|
| `GET /health/live` | 3.6 / 7.3 | 5.7 / 10.4 |
| `GET /api/jobs` (DB query) | 4.9 / 9.4 | 9.2 / 17.7 |
| `GET /api/configurations/parameters` | 4.2 / 9.1 | 6.1 / 11.1 |

The security layer adds ≈ 2-4 ms per request here (one indexed API-key lookup, mostly), rate
limiting disabled for this measurement. These are single-client latencies, not a throughput or
load test; no concurrent-client load test was run.

### Orchestration overhead (6-trial random study, warm corpus)

| Path | seconds |
|---|---|
| direct `OptimizationService.run_optimization` | 7.34 |
| same study through `JobManager` (inline backend) | 7.54 |
| overhead | 0.20 s (2.7 %) |

Single run; the difference is within the machine noise of this shared host (a previous run
showed 0.09 s / 0.8 %). The claim supported is "small relative to trial cost", not a precise
percentage.

### Bounded concurrency (8 jobs × 5 trials × 0.2 s simulated work, thread backend)

| Slots (`MAX_CONCURRENT_JOBS`) | wall s | ideal s | peak jobs seen running |
|---|---|---|---|
| 1 | 9.05 | 8.0 | 1 |
| 2 | 4.58 | 4.0 | 2 |
| 4 | 2.50 | 2.0 | 4 |

Throughput scales with slots and the limit is never exceeded. (The first benchmark run
**exposed a real bug**: on SQLite the limit check was a separate SELECT, so parallel claims
could exceed it - peak 3 and 5 running at limits 1 and 4. The check is now inside the claiming
UPDATE and `test_concurrency_limit_holds_under_simultaneous_claims_on_sqlite` guards it.) The
fake service sleeps instead of computing, so this shows the scheduler's behaviour, not CPU
scaling of real studies.

## Not measured

- Celery end-to-end latency (submit → worker start) and worker throughput at scale.
- Behaviour under many concurrent HTTP clients, large result sets (10⁵ trials), or large audit
  logs (verify is O(n) per tenant).
- Real RAG systems, real LLM latency, or any cost/quality comparison of algorithms.
- Docker/network overheads.

## Reproducing

```bash
python scripts/bench_platform.py --quick --json-out bench.json   # ~2 minutes
python scripts/bench_platform.py                                  # larger samples
```

Needs the dev requirements (`pgserver`, `redislite`); without them the PostgreSQL/Redis
sections are skipped and the output says so.
