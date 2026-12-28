#!/usr/bin/env python3
"""End-to-end smoke test for a RUNNING RAGOptima stack (compose, CI service containers, k8s...).

    python scripts/smoke_stack.py --base-url http://localhost:8000 --admin-key "$BOOTSTRAP_KEY"

Checks: readiness (DB at Alembic head, broker), auth enforcement, tenant key minting, a real
background job through the worker (idempotent submit), job status/progress, trials + report,
audit trail and its hash-chain verification, and cancellation. Exit code 0 = all passed.
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Any

import httpx


def wait_for(pred: Any, timeout: float, what: str, step: float = 0.5) -> Any:
    end = time.time() + timeout
    last: Any = None
    while time.time() < end:
        try:
            last = pred()
            if last:
                return last
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(step)
    raise SystemExit(f"FAIL: timed out waiting for {what} (last={last!r})")


def check(cond: bool, msg: str) -> None:
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--admin-key", required=True, help="RAGOPTIMA_BOOTSTRAP_ADMIN_KEY")
    ap.add_argument("--timeout", type=float, default=240)
    ap.add_argument("--trials", type=int, default=3)
    args = ap.parse_args()
    admin = {"X-API-Key": args.admin_key}
    c = httpx.Client(base_url=args.base_url, timeout=30)

    ready = wait_for(lambda: (r := c.get("/health/ready")).status_code == 200 and r.json(),
                     args.timeout, "API readiness")
    print("readiness:", ready["checks"])
    check(ready["checks"]["database"] == "ok", "database reachable")
    check(not ready["checks"]["schema"].startswith(("behind", "not migrated")),
          f"schema state: {ready['checks']['schema']}")
    check(c.get("/api/jobs").status_code == 401, "unauthenticated request is rejected")

    tenant = f"smoke-{int(time.time())}"
    r = c.post("/api/admin/api-keys", headers=admin,
               json={"name": "smoke-operator", "role": "operator", "tenant_id": tenant})
    check(r.status_code == 201, "operator key minted for a fresh tenant")
    op = {"X-API-Key": r.json()["api_key"]}

    body = {"name": "smoke", "algorithm": "random", "max_trials": args.trials, "seed": 1}
    first = c.post("/api/jobs/optimization", json=body, headers={**op, "Idempotency-Key": "smoke-1"})
    second = c.post("/api/jobs/optimization", json=body, headers={**op, "Idempotency-Key": "smoke-1"})
    check(first.status_code in (200, 202) and first.json()["id"] == second.json()["id"],
          "idempotent submit returns the same job")
    jid = first.json()["id"]
    done = wait_for(lambda: (j := c.get(f"/api/jobs/{jid}", headers=op).json())["status"]
                    in ("succeeded", "failed") and j, args.timeout, "job to finish")
    check(done["status"] == "succeeded", f"job succeeded (attempt {done['attempt']})")
    check(done["result"]["n_trials"] == args.trials, f"{args.trials} trials recorded")
    sid = done["study_id"]
    trials = c.get(f"/api/optimization/{sid}/trials", headers=op).json()
    check(trials["total"] == args.trials, "trials readable through the tenant's own key")
    check(c.get(f"/api/reports/{sid}", headers=op).status_code == 200, "report available")
    other = c.post("/api/admin/api-keys", headers=admin,
                   json={"name": "other", "role": "viewer", "tenant_id": tenant + "-other"}).json()
    check(c.get(f"/api/jobs/{jid}", headers={"X-API-Key": other["api_key"]}).status_code == 404,
          "other tenant cannot see the job")

    long_job = c.post("/api/jobs/optimization", json={**body, "max_trials": 60, "seed": 2},
                      headers=op).json()
    wait_for(lambda: c.get(f"/api/jobs/{long_job['id']}", headers=op).json()["status"] == "running"
             or c.get(f"/api/jobs/{long_job['id']}", headers=op).json()["status"] == "succeeded",
             args.timeout, "second job to start")
    c.post(f"/api/jobs/{long_job['id']}/cancel", headers=op)
    final = wait_for(lambda: (j := c.get(f"/api/jobs/{long_job['id']}", headers=op).json())["status"]
                     in ("cancelled", "succeeded") and j, args.timeout, "cancellation")
    check(final["status"] == "cancelled", "running job cancelled cooperatively")

    audit = c.get("/api/audit/events", params={"tenant_id": tenant, "limit": 200}, headers=admin).json()
    actions = {e["action"] for e in audit["items"]}
    check({"job.submit", "job.succeeded", "job.cancel"} <= actions, "audit trail has job events")
    ver = c.get("/api/audit/verify", params={"tenant_id": tenant}, headers=admin).json()
    check(ver["ok"] is True, f"audit hash chain verifies ({ver['events_checked']} events)")
    print("SMOKE PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
