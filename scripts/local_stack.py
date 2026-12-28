"""Bring up PG16 + Redis + migrate + API + worker + beat as local processes (what the compose
`stack` profile runs, minus Docker) and run scripts/smoke_stack.py against it. Dev helper:

    python scripts/local_stack.py            # prints SMOKE PASSED on success

Uses the pgserver / redislite wheels from requirements-dev.in."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> int:
    import pgserver
    import redislite

    root = Path(tempfile.mkdtemp(prefix="rgo-stack-"))
    srv = pgserver.get_server(root / "pg")
    srv.psql("CREATE DATABASE ragoptima;")
    srv.psql("CREATE DATABASE ragoptima_optuna;")
    base = srv.get_uri().replace("postgresql://", "postgresql+psycopg://")
    rport, aport = free_port(), free_port()
    rds = redislite.Redis(str(root / "redis.db"), serverconfig={"port": str(rport), "bind": "127.0.0.1"})
    env = {**os.environ,
           "RAGOPTIMA_DATABASE_URL": base.replace("/postgres?", "/ragoptima?"),
           "RAGOPTIMA_OPTUNA_STORAGE_URL": base.replace("/postgres?", "/ragoptima_optuna?"),
           "RAGOPTIMA_REDIS_URL": f"redis://127.0.0.1:{rport}/0",
           "RAGOPTIMA_EXECUTION_BACKEND": "celery", "RAGOPTIMA_AUTH_MODE": "api_key",
           "RAGOPTIMA_BOOTSTRAP_ADMIN_KEY": "local-stack-admin-key",
           "RAGOPTIMA_KEY_HASH_SECRET": "local-stack-pepper", "RAGOPTIMA_DATA_DIR": str(root / "data"),
           "RAGOPTIMA_LOG_LEVEL": "WARNING", "RAGOPTIMA_LOG_JSON": "true",
           "RAGOPTIMA_BEAT_SCHEDULE_FILE": str(root / "beat-schedule")}
    exe = [sys.executable, "-m", "ragoptima.cli"]
    subprocess.run([*exe, "db", "upgrade"], env=env, check=True)
    subprocess.run([*exe, "db", "check"], env=env, check=True)
    procs = [subprocess.Popen([*exe, "serve", "--port", str(aport)], env=env),
             subprocess.Popen([*exe, "worker", "--concurrency", "2"], env=env),
             subprocess.Popen([*exe, "beat"], env=env)]
    try:
        end = time.time() + 120
        while time.time() < end:
            try:
                if httpx.get(f"http://127.0.0.1:{aport}/health/ready", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.5)
        rc = subprocess.run([sys.executable, str(Path(__file__).with_name("smoke_stack.py")),
                             "--base-url", f"http://127.0.0.1:{aport}",
                             "--admin-key", "local-stack-admin-key"]).returncode
        beat_alive = procs[2].poll() is None
        print(f"beat process alive: {beat_alive}; schedule file written: "
              f"{any(p.name.startswith('beat-schedule') for p in root.iterdir())}")
        return rc if beat_alive else 1
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
        rds.shutdown()
        srv.cleanup()


if __name__ == "__main__":
    sys.exit(main())
