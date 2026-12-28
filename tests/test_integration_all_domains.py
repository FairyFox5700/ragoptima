"""Final integration QA: every merged domain behind ONE app with platform auth enabled.

Covers connectors/catalog/datasets/evaluators/search spaces/analytics/jobs/audit together:
RBAC applies to the routes the sibling branches added, tenant isolation covers analytics
and comparison resources, and the legacy single ``--api-key`` still protects every router.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from ragoptima.api.app import Settings, create_app
from ragoptima.settings import PlatformSettings

START = {"name": "int-all", "algorithm": "random", "mode": "balanced", "max_trials": 6, "seed": 3,
         "search_space": "demo"}


def h(key: str) -> dict[str, str]:
    return {"X-API-Key": key}


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    d = tmp_path_factory.mktemp("all-domains")
    ps = PlatformSettings(
        auth_mode="api_key", bootstrap_admin_key="boot-key", key_hash_secret="pepper",
        encryption_keys=Fernet.generate_key().decode(), rate_limit_per_minute=100000,
        rate_limit_burst=100000, execution_backend="inline")
    app = create_app(Settings(database_url=f"sqlite:///{(d / 'x.db').as_posix()}",
                              data_dir=str(d), world_seed=7, platform=ps))
    with TestClient(app) as c:
        def mint(role: str, tenant: str) -> str:
            r = c.post("/api/admin/api-keys", headers=h("boot-key"),
                       json={"name": f"{role}-{tenant}", "role": role, "tenant_id": tenant})
            assert r.status_code == 201, r.text
            return r.json()["api_key"]

        keys = SimpleNamespace(op_a=mint("operator", "acme"), viewer_a=mint("viewer", "acme"),
                               op_b=mint("operator", "globex"))
        sid = c.post("/api/optimization/start", json=START, headers=h(keys.op_a))
        assert sid.status_code == 200, sid.text
        yield SimpleNamespace(c=c, keys=keys, sid=sid.json()["study_id"])


READ_PATHS = ["/api/connectors/types", "/api/applications", "/api/datasets", "/api/search-spaces",
              "/api/configurations", "/api/configurations/parameters", "/api/evaluators",
              "/api/metrics", "/api/baselines", "/api/comparisons", "/api/prompt-optimizers",
              "/api/datasets/demo/statistics", "/api/application/capabilities"]


@pytest.mark.parametrize("path", READ_PATHS)
def test_every_domain_readable_by_viewer_and_401_without_key(stack, path):
    assert stack.c.get(path).status_code == 401, path
    r = stack.c.get(path, headers=h(stack.keys.viewer_a))
    assert r.status_code == 200, (path, r.status_code, r.text[:200])


def test_viewer_cannot_mutate_any_domain(stack):
    c, v = stack.c, h(stack.keys.viewer_a)
    sid = stack.sid
    attempts = [
        ("post", "/api/datasets/import", {"name": "x", "format": "json", "content": "[]"}),
        ("post", "/api/datasets", {"name": "x"}),
        ("post", "/api/applications", {"name": "x", "type": "synthetic", "spec": {}}),
        ("post", "/api/search-spaces", {"name": "x"}),
        ("post", "/api/configurations", {"name": "x"}),
        ("post", "/api/configurations/parameters", {}),
        ("post", "/api/baselines", {}),
        ("post", "/api/comparisons", {}),
        ("post", f"/api/reports/{sid}/analytics", None),
        ("delete", "/api/datasets/demo", None),
        ("put", "/api/applications/demo", {"description": "x"}),
        ("post", "/api/prompt-optimizers/select", {}),
    ]
    for method, path, body in attempts:
        r = getattr(c, method)(path, headers=v, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, (method, path, r.status_code, r.text[:200])


def test_operator_flow_across_domains_and_audit_trail(stack):
    c, op = stack.c, h(stack.keys.op_a)
    csv = ("question,expected_answer,partition\n"
           + "\n".join(f"Question number {i} about clause {i}?,Answer {i},"
                       f"{'train' if i < 6 else 'validation' if i < 8 else 'holdout'}"
                       for i in range(10)))
    r = c.post("/api/datasets/import", headers=op,
               json={"name": "int-ds", "format": "csv", "content": csv})
    assert r.status_code == 201, r.text
    ds = r.json()["id"] if "id" in r.json() else r.json()["dataset_id"]
    assert c.get(f"/api/datasets/{ds}/statistics", headers=op).status_code == 200
    assert c.get(f"/api/datasets/{ds}/quality", headers=op).status_code == 200
    # analytics for the study created through the legacy sync route
    for p in ("parameter-importance", "recommendations", "tradeoffs"):
        rr = c.get(f"/api/optimization/{stack.sid}/{p}", headers=op, params={"min_samples": 5})
        assert rr.status_code in (200, 400), (p, rr.status_code, rr.text[:200])
    rep = c.post(f"/api/reports/{stack.sid}/analytics", headers=op, params={"min_samples": 5})
    assert rep.status_code == 200, rep.text
    assert c.get(f"/api/reports/{stack.sid}", headers=op).status_code == 200
    # job path (inline backend) produces a study the analytics layer can read
    j = c.post("/api/jobs/optimization", headers={**op, "Idempotency-Key": "k1"},
               json={"name": "j", "algorithm": "random", "max_trials": 4, "seed": 1})
    assert j.status_code in (200, 202), j.text
    assert j.json()["status"] == "succeeded", j.json()
    jsid = j.json()["study_id"]
    assert c.get(f"/api/optimization/{jsid}/analyses", headers=op).status_code == 200
    # admin-only audit verification still sees an intact chain after all those writes
    ver = c.get("/api/audit/verify", headers=h("boot-key"))
    assert ver.status_code == 200 and ver.json()["ok"] is True, ver.text


def test_other_tenant_cannot_read_study_analytics_or_comparisons(stack):
    c = stack.c
    ok, other = h(stack.keys.op_a), h(stack.keys.op_b)
    rep = c.post(f"/api/reports/{stack.sid}/analytics", headers=ok, params={"min_samples": 5})
    aid = rep.json()["analysis_id"]
    for path in (f"/api/optimization/{stack.sid}/analyses", f"/api/reports/{stack.sid}/analytics",
                 f"/api/optimization/{stack.sid}/recommendations"):
        assert c.get(path, headers=other).status_code == 404, path
    # analysis ids are not in the path-param tenant check list
    leak = c.get(f"/api/analyses/{aid}", headers=other)
    assert leak.status_code == 404, f"cross-tenant analysis read: {leak.status_code}"


def test_other_tenant_cannot_compare_or_list_foreign_evaluations(stack):
    c = stack.c
    ok, other = h(stack.keys.op_a), h(stack.keys.op_b)
    evals = c.get("/api/evaluations", headers=ok, params={"study_id": stack.sid}).json()["items"]
    by_kind = {e["kind"]: e["id"] for e in evals}
    body = {"baseline_evaluation_id": by_kind["baseline_validation"],
            "candidate_evaluation_id": by_kind["validation"], "seed": 1}
    mine = c.post("/api/comparisons", headers=ok, json=body)
    assert mine.status_code == 200, mine.text
    assert c.post("/api/comparisons", headers=other, json=body).status_code in (403, 404)
    cid = mine.json()["comparison_id"]
    assert c.get(f"/api/comparisons/{cid}", headers=other).status_code == 404
    listing = c.get("/api/comparisons", headers=other).json()
    assert cid not in [x["comparison_id"] for x in listing["items"]]


def test_legacy_single_api_key_protects_every_router(tmp_path):
    app = create_app(Settings(database_url=f"sqlite:///{(tmp_path / 'l.db').as_posix()}",
                              data_dir=str(tmp_path), world_seed=7, api_key="s3cret"))
    with TestClient(app) as c:
        for path in READ_PATHS:
            assert c.get(path).status_code == 401, path
            assert c.get(path, headers=h("s3cret")).status_code == 200, path
        assert c.post("/api/datasets/import", json={}).status_code == 401
        assert c.post("/api/applications", json={}).status_code == 401
        assert c.get("/health").status_code == 200
