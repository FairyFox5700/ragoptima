"""Catalog tenancy: applications, datasets, configurations, search spaces, baselines, custom
parameters/constraints and the catalog audit trail are scoped per tenant.

Two tenants (acme, globex) share ONE deployment. Every test asserts both directions: the owner
keeps full access and the other tenant gets 404 - on read, on write and in listings - without
learning that the record exists. The built-in demo records stay readable by everyone and writable
by no one.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from ragoptima.persistence.catalog_repo import CatalogRepository
from ragoptima.persistence.db import Database
from tests.support.fake_rag import SECRET, connector_spec, dataset_cases, start_server
from tests.support.stack import h, running_stack


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    server = start_server()
    try:
        with running_stack(tmp_path_factory.mktemp("tenancy")) as st:
            st.c.put("/api/connection-settings/rag-prod", headers=h(st.keys.admin_a),
                     json={"kind": "http", "secrets": {"api_key": SECRET}})
            yield SimpleNamespace(**vars(st), server=server, A=h(st.keys.admin_a),
                                  B=h(st.keys.admin_b), Aop=h(st.keys.op_a), Bop=h(st.keys.op_b))
    finally:
        server.stop()


def uid() -> str:
    return uuid.uuid4().hex[:8]


def make_app(env, headers, name=None):
    r = env.c.post("/api/applications", headers=headers, json={
        "name": name or f"app-{uid()}", "type": "blackbox_http",
        "spec": connector_spec(env.server.url)})
    assert r.status_code == 201, r.text
    return r.json()


def make_ds(env, headers, name=None, n=60):
    r = env.c.post("/api/datasets", headers=headers,
                   json={"name": name or f"ds-{uid()}", "cases": dataset_cases()[:n]})
    assert r.status_code == 201, r.text
    return r.json()


def make_space(env, headers, name=None, app_id=None):
    body = {"name": name or f"sp-{uid()}",
            "definition": {"parameters": {"top_k": {"minimum": 2, "maximum": 10}}}}
    if app_id:
        body["application_id"] = app_id
    r = env.c.post("/api/search-spaces", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def not_found(r):
    assert r.status_code == 404, (r.request.method, r.request.url.path, r.status_code, r.text)
    assert r.json()["error"]["code"] == "not_found"


# ------------------------------------------------------------------------------- applications
def test_applications_are_invisible_and_immutable_for_other_tenants(env):
    a = make_app(env, env.A)
    c, B = env.c, env.B
    assert a["id"] not in {x["id"] for x in c.get("/api/applications", headers=B).json()["items"]}
    assert a["id"] in {x["id"] for x in c.get("/api/applications", headers=env.A).json()["items"]}
    base = f"/api/applications/{a['id']}"
    not_found(c.get(base, headers=B))
    not_found(c.put(base, headers=B, json={"description": "hijacked"}))
    not_found(c.delete(base, headers=B))
    not_found(c.post(f"{base}/test-connection", headers=B, json={}))
    not_found(c.get(f"{base}/capabilities", headers=B))
    not_found(c.post(f"{base}/preview-request", headers=B, json={"query": "x"}))
    not_found(c.get(f"{base}/baseline", headers=B))
    assert c.get(base, headers=env.A).json()["description"] == ""  # untouched
    assert c.get(base, headers=env.A).json()["tenant_id"] == "acme"


def test_application_names_are_unique_per_tenant_not_globally(env):
    name = f"shared-{uid()}"
    make_app(env, env.A, name)
    make_app(env, env.B, name)  # same name, other tenant: fine
    dup = env.c.post("/api/applications", headers=env.A, json={
        "name": name, "type": "blackbox_http", "spec": connector_spec(env.server.url)})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "duplicate_name"


# ------------------------------------------------------------------------------- built-ins
def test_builtin_demo_records_are_readable_by_all_and_writable_by_none(env):
    c = env.c
    for headers in (env.A, env.B):
        assert c.get("/api/applications/demo", headers=headers).status_code == 200
        assert c.get("/api/datasets/demo", headers=headers).status_code == 200
        spaces = c.get("/api/search-spaces", headers=headers).json()["items"]
        demo_space = next(s for s in spaces if s["name"] == "demo-legal-rag")
        assert demo_space["builtin"] is True
        assert c.get(f"/api/search-spaces/{demo_space['id']}", headers=headers).status_code == 200
        for r in (c.put("/api/applications/demo", headers=headers, json={"description": "x"}),
                  c.delete("/api/applications/demo", headers=headers),
                  c.patch("/api/datasets/demo", headers=headers, json={"description": "x"}),
                  c.delete("/api/datasets/demo", headers=headers),
                  c.put(f"/api/search-spaces/{demo_space['id']}", headers=headers,
                        json={"description": "x"}),
                  c.delete(f"/api/search-spaces/{demo_space['id']}", headers=headers)):
            assert r.status_code == 409 and r.json()["error"]["code"] == "read_only", r.text


# ------------------------------------------------------------------------------- datasets
def test_datasets_are_invisible_and_immutable_for_other_tenants(env):
    d = make_ds(env, env.A)
    c, B = env.c, env.B
    assert d["id"] not in {x["id"] for x in c.get("/api/datasets", headers=B).json()["items"]}
    base = f"/api/datasets/{d['id']}"
    for path in ("", "/versions", "/statistics", "/quality", "/cases", "/export"):
        not_found(c.get(base + path, headers=B))
    not_found(c.get(f"{base}/cases/q1", headers=B))
    not_found(c.patch(base, headers=B, json={"description": "x"}))
    not_found(c.delete(base, headers=B))
    not_found(c.post(f"{base}/duplicate", headers=B, json={"name": "steal"}))
    not_found(c.post(f"{base}/versions", headers=B, json={"remove_case_ids": ["q1"]}))
    assert c.get(base, headers=env.A).status_code == 200


def test_dataset_names_unique_per_tenant_and_in_use_check_does_not_cross_tenants(env):
    name = f"same-content-{uid()}"
    a, b = make_ds(env, env.A, name), make_ds(env, env.B, name)  # identical content too
    assert a["content_hash"] == b["content_hash"]
    sid = env.c.post("/api/optimization/start", headers=env.Aop, json={
        "name": "uses-a", "algorithm": "random", "max_trials": 2, "seed": 1,
        "application_id": "demo", "dataset_id": a["id"]}).json()["study_id"]
    in_use = env.c.delete(f"/api/datasets/{a['id']}", headers=env.A)
    assert in_use.status_code == 409 and in_use.json()["error"]["code"] == "in_use"
    assert in_use.json()["error"]["details"]["study_ids"] == [sid]
    # globex owns a dataset with the very same content: acme's study must neither block its
    # deletion nor be disclosed to it
    gone = env.c.delete(f"/api/datasets/{b['id']}", headers=env.B)
    assert gone.status_code == 204, gone.text


def test_holdout_reveal_audit_is_visible_to_its_tenant_only(env):
    d = make_ds(env, env.A)
    r = env.c.get(f"/api/datasets/{d['id']}/cases", headers=env.A, params={
        "partition": "holdout", "reveal_holdout": True, "reason": "tenancy audit test"})
    assert r.status_code == 200
    mine = env.c.get("/api/audit", headers=env.A, params={"subject_id": d["id"]}).json()
    assert mine["total"] == 1 and mine["items"][0]["kind"] == "dataset.holdout_revealed"
    other = env.c.get("/api/audit", headers=env.B, params={"subject_id": d["id"]}).json()
    assert other["total"] == 0 and other["items"] == []


# ------------------------------------------------------------------------------- search spaces
def test_search_spaces_are_invisible_and_immutable_for_other_tenants(env):
    s = make_space(env, env.A)
    c, B = env.c, env.B
    assert s["id"] not in {x["id"] for x in c.get("/api/search-spaces", headers=B).json()["items"]}
    base = f"/api/search-spaces/{s['id']}"
    for path in ("", "/versions", "/export"):
        not_found(c.get(base + path, headers=B))
    not_found(c.put(base, headers=B, json={"description": "x"}))
    not_found(c.put(base, headers=B, json={"definition": {"parameters": {"top_k": None}}}))
    not_found(c.delete(base, headers=B))
    assert c.get(f"{base}/versions", headers=env.A).json()["total"] == 1


def test_search_space_cannot_be_linked_to_or_validated_against_a_foreign_application(env):
    a = make_app(env, env.A)
    body = {"name": f"x-{uid()}", "application_id": a["id"],
            "definition": {"parameters": {"top_k": None}}}
    not_found(env.c.post("/api/search-spaces", headers=env.B, json=body))
    not_found(env.c.post("/api/search-spaces/validate", headers=env.B, json={
        "definition": body["definition"], "application_id": a["id"]}))
    name = f"dup-{uid()}"
    make_space(env, env.A, name)
    make_space(env, env.B, name)  # same name in another tenant is fine


# ------------------------------------------------------------------------------- configurations
def test_configurations_are_invisible_and_immutable_for_other_tenants(env):
    c, B = env.c, env.B
    cfg = c.post("/api/configurations", headers=env.A, json={
        "values": {"top_k": 6}, "name": "acme-secret-tuning"}).json()
    cid = cfg["config_id"]
    assert cid not in {x["config_id"] for x in
                       c.get("/api/configurations", headers=B).json()["items"]}
    for path in ("", "/history", "/export"):
        not_found(c.get(f"/api/configurations/{cid}{path}", headers=B))
    not_found(c.patch(f"/api/configurations/{cid}", headers=B, json={"name": "x"}))
    not_found(c.post(f"/api/configurations/{cid}/versions", headers=B, json={"overrides": {}}))
    mine = c.post("/api/configurations", headers=B, json={"values": {"top_k": 3}}).json()
    not_found(c.get(f"/api/configurations/{mine['config_id']}/diff/{cid}", headers=B))
    not_found(c.get(f"/api/configurations/{cid}/diff/{mine['config_id']}", headers=B))
    not_found(c.post("/api/configurations", headers=B, json={"values": {"top_k": 4},
                                                              "parent_id": cid}))
    not_found(c.post("/api/configurations/validate", headers=B, json={
        "values": {"top_k": 4}, "baseline_config_id": cid}))
    a = make_app(env, env.A)
    not_found(c.post("/api/configurations", headers=B, json={"values": {"top_k": 4},
                                                              "application_id": a["id"]}))
    assert c.get(f"/api/configurations/{cid}", headers=env.A).json()["name"] == "acme-secret-tuning"


def test_a_studys_winner_configuration_belongs_to_the_studys_tenant(env):
    res = env.c.post("/api/optimization/start", headers=env.Aop, json={
        "name": "w", "algorithm": "random", "max_trials": 3, "seed": 2}).json()
    cid = res["winner_config_id"]
    assert env.c.get(f"/api/configurations/{cid}", headers=env.A).status_code == 200
    not_found(env.c.get(f"/api/configurations/{cid}", headers=env.B))
    not_found(env.c.get(f"/api/configurations/{cid}/export", headers=env.B))


# ------------------------------------------------------------------------------- baselines
def test_baselines_are_scoped_to_their_tenant(env):
    body = {"application_id": "demo", "dataset_id": "demo", "max_cases": 8}
    r = env.c.post("/api/baselines", headers=env.Aop, json=body)
    assert r.status_code == 201, r.text
    eid = r.json()["id"]
    assert env.c.get(f"/api/baselines/{eid}", headers=env.A).status_code == 200
    assert eid in {x["id"] for x in env.c.get("/api/baselines", headers=env.A).json()["items"]}
    not_found(env.c.get(f"/api/baselines/{eid}", headers=env.B))
    assert eid not in {x["id"] for x in env.c.get("/api/baselines", headers=env.B).json()["items"]}
    not_found(env.c.get("/api/applications/demo/baseline", headers=env.B))  # nothing of acme's
    assert env.c.get("/api/applications/demo/baseline", headers=env.A).json()["id"] == eid
    # the baseline's configuration snapshot is acme's, too
    cfg_id = r.json()["config_id"]
    not_found(env.c.get(f"/api/configurations/{cfg_id}", headers=env.B))
    # and a foreign tenant cannot base its own baseline on acme's configuration or dataset
    a_ds = make_ds(env, env.A)
    not_found(env.c.post("/api/baselines", headers=env.Bop, json={
        "application_id": "demo", "dataset_id": a_ds["id"]}))
    not_found(env.c.post("/api/baselines", headers=env.Bop, json={
        "application_id": "demo", "dataset_id": "demo", "config_id": cfg_id}))


# ------------------------------------------------------------------------------- parameters
def test_custom_parameters_and_constraints_are_per_tenant(env):
    c = env.c
    pid = f"knob_{uid()}".replace("-", "_")
    param = {"id": pid, "display_name": "Knob", "category": "retrieval", "type": "int",
             "default": 3, "minimum": 1, "maximum": 9}
    assert c.post("/api/configurations/parameters", headers=env.A, json=param).status_code == 201
    not_found(c.get(f"/api/configurations/parameters/{pid}", headers=env.B))
    assert pid not in {p["id"] for p in c.get("/api/configurations/parameters", headers=env.B,
                                              params={"limit": 200}).json()["items"]}
    # B's registry has no such parameter: configurations naming it are rejected for B only
    ok = c.post("/api/configurations/validate", headers=env.A, json={"values": {pid: 4}}).json()
    bad = c.post("/api/configurations/validate", headers=env.B, json={"values": {pid: 4}}).json()
    assert ok["valid"] and not bad["valid"]
    # B can define a parameter with the same id independently; A's is unaffected
    assert c.post("/api/configurations/parameters", headers=env.B,
                  json={**param, "default": 5}).status_code == 201
    assert c.get(f"/api/configurations/parameters/{pid}", headers=env.A).json()["default"] == 3
    not_found(c.put(f"/api/configurations/parameters/{pid}_missing", headers=env.B,
                    json={**param, "id": f"{pid}_missing"}))

    cid = f"cap_{uid()}".replace("-", "_")
    spec = {"id": cid, "message": "top_k must stay at or below 8", "kind": "le", "left": "top_k",
            "right_value": 8}
    assert c.post("/api/configurations/constraints", headers=env.A, json=spec).status_code == 201
    a_bad = c.post("/api/configurations/validate", headers=env.A, json={"values": {"top_k": 12}})
    b_ok = c.post("/api/configurations/validate", headers=env.B, json={"values": {"top_k": 12}})
    assert not a_bad.json()["valid"] and b_ok.json()["valid"], "A's constraint must not bind B"
    assert cid not in {x["id"] for x in c.get("/api/configurations/constraints",
                                              headers=env.B).json()["items"]}
    not_found(c.delete(f"/api/configurations/constraints/{cid}", headers=env.B))
    assert c.delete(f"/api/configurations/constraints/{cid}", headers=env.A).status_code == 204


# ------------------------------------------------------------------------------- repository
def test_a_tenant_bound_repository_cannot_touch_another_tenants_rows(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'r.db').as_posix()}")
    db.create_all()
    a, b = CatalogRepository(db, "acme"), CatalogRepository(db, "globex")
    app = a.create_application(name="x", type="blackbox_http", description="", spec={},
                               spec_hash="h")
    for call in (lambda: b.get_application(app["id"]),
                 lambda: b.update_application(app["id"], name="evil"),
                 lambda: b.delete_application(app["id"]),
                 lambda: b.save_test_result(app["id"], {"ok": True})):
        with pytest.raises(KeyError):
            call()
    assert b.list_applications()[1] == 0 and a.list_applications()[1] == 1
    assert a.get_application(app["id"])["name"] == "x"
