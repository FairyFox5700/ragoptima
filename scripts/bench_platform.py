#!/usr/bin/env python3
"""Platform/infrastructure micro-benchmarks (NOT optimization-quality benchmarks).

    python scripts/bench_platform.py [--quick] [--json-out bench.json]

Measures, on the machine it runs on:
  1. job-store + audit-log write throughput, SQLite vs PostgreSQL 16 (pgserver)
  2. rate-limiter decision cost, local token bucket vs Redis (redislite)
  3. HTTP latency of the guard/middleware pipeline against a real uvicorn process
  4. orchestration overhead: the same study run directly vs through a job (inline)
  5. bounded concurrency: wall time of N sleep-based jobs under different slot limits
All numbers are machine-specific; BENCHMARKS.md records the environment next to them.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import httpx  # noqa: E402

from ragoptima.observability.telemetry import Telemetry  # noqa: E402
from ragoptima.orchestration.backends import InlineBackend, ThreadBackend  # noqa: E402
from ragoptima.orchestration.executor import JobExecutor  # noqa: E402
from ragoptima.orchestration.jobs import JobStore  # noqa: E402
from ragoptima.orchestration.manager import Actor, JobManager  # noqa: E402
from ragoptima.persistence import migrate  # noqa: E402
from ragoptima.persistence.db import Database  # noqa: E402
from ragoptima.security.audit import AuditLog  # noqa: E402
from ragoptima.security.ratelimit import RedisFixedWindowLimiter, TokenBucketLimiter  # noqa: E402
from ragoptima.settings import PlatformSettings  # noqa: E402


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def timeit(fn, n: int) -> dict:
    lat = []
    t0 = time.perf_counter()
    for i in range(n):
        s = time.perf_counter()
        fn(i)
        lat.append((time.perf_counter() - s) * 1000)
    wall = time.perf_counter() - t0
    return {"n": n, "ops_per_s": round(n / wall, 1), "p50_ms": round(pct(lat, 0.5), 3),
            "p95_ms": round(pct(lat, 0.95), 3)}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def bench_db(label: str, url: str, n: int) -> dict:
    migrate.upgrade(url)
    db = Database(url)
    store = JobStore(db)
    audit = AuditLog(db)
    out: dict = {}
    out["job_submit"] = timeit(lambda i: store.submit("bench", {"i": i}, f"k{label}{i}-{time.time()}"), n)
    ids = [j["id"] for j in store.list_jobs("bench", limit=n)[1]][:n]
    out["job_claim_succeed"] = timeit(
        lambda i: (store.claim(ids[i], "w", 10_000, 10_000), store.succeed(ids[i], "w", {})), len(ids))
    out["audit_record"] = timeit(lambda i: audit.record(tenant_id="bench", actor="u", action="a",
                                                       details={"i": i}), n)
    out["audit_verify_ms"] = round(timeit(lambda i: audit.verify("bench"), 1)["p50_ms"], 1)
    out["audit_events_verified"] = n
    return out


def bench_ratelimit(redis_url: str | None, n: int) -> dict:
    local = TokenBucketLimiter(10**9, 10**9)
    out = {"token_bucket": timeit(lambda i: local.check(f"k{i % 100}"), n)}
    if redis_url:
        import redis

        rl = RedisFixedWindowLimiter(redis.Redis.from_url(redis_url), 10**9, local)
        out["redis_fixed_window"] = timeit(lambda i: rl.check(f"k{i % 100}"), n)
    return out


def bench_http(n: int) -> dict:
    root = tempfile.mkdtemp(prefix="rgo-bench-")
    port = free_port()
    env = {**os.environ, "RAGOPTIMA_DATA_DIR": root, "RAGOPTIMA_AUTH_MODE": "api_key",
           "RAGOPTIMA_BOOTSTRAP_ADMIN_KEY": "bench-key", "RAGOPTIMA_KEY_HASH_SECRET": "bench",
           "RAGOPTIMA_RATE_LIMIT_ENABLED": "false", "RAGOPTIMA_LOG_LEVEL": "ERROR"}
    off = {**env, "RAGOPTIMA_AUTH_MODE": "disabled", "RAGOPTIMA_BOOTSTRAP_ADMIN_KEY": ""}
    res: dict = {}
    for name, e in (("auth_on_rbac_tenant_audit", env), ("auth_off", off)):
        port = free_port()
        p = subprocess.Popen([sys.executable, "-m", "ragoptima.cli", "serve", "--port", str(port)],
                             env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            c = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30)
            for _ in range(240):
                try:
                    if c.get("/health/live").status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.25)
            h = {"X-API-Key": "bench-key"} if name.startswith("auth_on") else {}
            res[name] = {
                "GET /health/live": timeit(lambda i: c.get("/health/live"), n),
                "GET /api/jobs": timeit(lambda i: c.get("/api/jobs", headers=h), n),
                "GET /api/configurations/parameters": timeit(
                    lambda i: c.get("/api/configurations/parameters", headers=h), n),
            }
        finally:
            p.terminate()
            p.wait(timeout=20)
    return res


def bench_overhead(trials: int) -> dict:
    from ragoptima.demo import build_spec
    from ragoptima.optimization.engine import Algorithm
    from ragoptima.orchestration.runtime import make_service_factory, spec_validator

    root = Path(tempfile.mkdtemp(prefix="rgo-ovh-"))
    db = Database(f"sqlite:///{root / 'o.db'}")
    db.create_all()
    factory = make_service_factory(db, root)
    spec = build_spec(algorithm=Algorithm.RANDOM, max_trials=trials, seed=1, name="ovh")
    factory()  # warm the world cache so both paths exclude corpus generation
    t = time.perf_counter()
    factory().run_optimization(spec)
    direct = time.perf_counter() - t
    store = JobStore(db)
    st = PlatformSettings()
    ex = JobExecutor(store, factory, st, telemetry=Telemetry(), owner="bench")
    mgr = JobManager(store, InlineBackend(ex), st, validate_spec=spec_validator, telemetry=Telemetry())
    t = time.perf_counter()
    mgr.submit(Actor(id="b", tenant_id="t"), spec.model_dump(mode="json"), "ovh-1")
    job = time.perf_counter() - t
    return {"trials": trials, "direct_s": round(direct, 2), "via_job_s": round(job, 2),
            "overhead_s": round(job - direct, 2), "overhead_pct": round(100 * (job - direct) / direct, 1)}


def bench_concurrency(n_jobs: int, trials: int, delay: float) -> list[dict]:
    from tests.fakes import FakeService, FakeWorld, job_spec

    rows = []
    for slots in (1, 2, 4):
        root = Path(tempfile.mkdtemp(prefix="rgo-conc-"))
        db = Database(f"sqlite:///{root / 'c.db'}")
        db.create_all()
        world = FakeWorld(total_trials=trials)
        world.trial_delay = delay
        st = PlatformSettings(max_concurrent_jobs=slots, max_concurrent_jobs_per_tenant=slots,
                              job_heartbeat_seconds=5, job_retry_backoff_seconds=0)
        store = JobStore(db)
        ex = JobExecutor(store, lambda: FakeService(world), st, telemetry=Telemetry(), owner="b")  # type: ignore[arg-type,return-value]
        be = ThreadBackend(ex, workers=8)  # 8 threads available; the DB limit is what bounds jobs
        mgr = JobManager(store, be, st, telemetry=Telemetry())
        peak = {"v": 0}
        stop = threading.Event()

        def watch() -> None:
            while not stop.is_set():
                peak["v"] = max(peak["v"], store.counts_by_status().get("running", 0))
                time.sleep(0.01)

        w = threading.Thread(target=watch, daemon=True)
        w.start()
        t = time.perf_counter()
        for i in range(n_jobs):
            mgr.submit(Actor(id="b", tenant_id="t"), job_spec(trials=trials, seed=i), f"c{i}")
        deadline = time.time() + 300
        while time.time() < deadline:
            c = store.counts_by_status()
            if c.get("succeeded", 0) == n_jobs:
                break
            # deferred jobs wait in the queue; recovery re-delivers them (what beat does in prod)
            mgr.recover(redispatch_queued_older_than=0)
            time.sleep(0.2)
        wall = time.perf_counter() - t
        stop.set()
        be.shutdown()
        rows.append({"slots": slots, "jobs": n_jobs, "wall_s": round(wall, 2),
                     "peak_running": peak["v"], "ideal_s": round(n_jobs * trials * delay / slots, 2)})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--json-out")
    a = ap.parse_args()
    n_db, n_rl, n_http = (150, 20000, 200) if a.quick else (400, 100000, 600)
    out: dict = {"env": {"python": platform.python_version(), "platform": platform.platform(),
                         "cpus": os.cpu_count()}}
    root = Path(tempfile.mkdtemp(prefix="rgo-bench-db-"))
    out["sqlite"] = bench_db("sqlite", f"sqlite:///{root / 'b.db'}", n_db)
    redis_url = None
    srv = rds = None
    try:
        import pgserver
        import redislite

        srv = pgserver.get_server(root / "pg")
        srv.psql("CREATE DATABASE bench;")
        out["env"]["postgres"] = srv.psql("SHOW server_version;").split("\n")[2].strip()
        out["postgresql"] = bench_db("pg", srv.get_uri().replace("postgresql://", "postgresql+psycopg://")
                                     .replace("/postgres?", "/bench?"), n_db)
        port = free_port()
        rds = redislite.Redis(str(root / "r.db"), serverconfig={"port": str(port), "bind": "127.0.0.1"})
        redis_url = f"redis://127.0.0.1:{port}/0"
    except Exception as e:  # noqa: BLE001
        out["env"]["note"] = f"PostgreSQL/Redis benchmarks skipped: {e}"
    out["ratelimit"] = bench_ratelimit(redis_url, n_rl)
    if rds:
        rds.shutdown()
    if srv:
        srv.cleanup()
    out["http"] = bench_http(n_http)
    out["orchestration_overhead"] = bench_overhead(6 if a.quick else 10)
    out["concurrency"] = bench_concurrency(8, 5, 0.2)
    text = json.dumps(out, indent=2)
    print(text)
    if a.json_out:
        Path(a.json_out).write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
