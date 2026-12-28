"""GET /api/optimization: the tenant-scoped study list the frontend needs."""

from __future__ import annotations

import pytest

from tests.support.stack import h, running_stack


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    with running_stack(tmp_path_factory.mktemp("studies")) as st:
        def run(key, name, algorithm="random", trials=2):
            r = st.c.post("/api/optimization/start", headers=h(key), json={
                "name": name, "algorithm": algorithm, "max_trials": trials, "seed": 1})
            assert r.status_code == 200, r.text
            return r.json()["study_id"]

        st.ids = {"a1": run(st.keys.op_a, "acme-alpha"), "a2": run(st.keys.op_a, "acme-beta",
                                                                     "tpe", 3),
                  "a3": run(st.keys.op_a, "acme_100%"), "b1": run(st.keys.op_b, "globex-one")}
        yield st


def names(r):
    return [i["name"] for i in r.json()["items"]]


def test_lists_only_the_callers_studies_newest_first(env):
    r = env.c.get("/api/optimization", headers=h(env.keys.viewer_a))  # read permission suffices
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3 and body["limit"] == 50 and body["offset"] == 0
    assert names(r) == ["acme_100%", "acme-beta", "acme-alpha"]
    assert env.ids["b1"] not in {i["id"] for i in body["items"]}
    assert names(env.c.get("/api/optimization", headers=h(env.keys.op_b))) == ["globex-one"]


def test_item_shape_is_compact_and_leaks_no_trial_or_spec_data(env):
    item = env.c.get("/api/optimization", headers=h(env.keys.op_a)).json()["items"][-1]
    assert item["id"] == env.ids["a1"] and item["algorithm"] == "random"
    assert item["status"] == "completed" and item["simulated"] is True
    assert item["n_trials"] == 2 and item["tenant_id"] == "acme"
    assert item["links"]["self"] == f"/api/optimization/{item['id']}"
    assert {"baseline_score", "holdout_improvement", "verdict", "created_at"} <= set(item)
    assert not ({"spec", "trials", "summary", "cases"} & set(item))


def test_filters_pagination_and_sorting(env):
    c, A = env.c, h(env.keys.op_a)
    assert names(c.get("/api/optimization", headers=A, params={"algorithm": "tpe"})) == \
        ["acme-beta"]
    assert names(c.get("/api/optimization", headers=A, params={"q": "alpha"})) == ["acme-alpha"]
    assert names(c.get("/api/optimization", headers=A, params={"q": "100%"})) == ["acme_100%"]
    assert c.get("/api/optimization", headers=A, params={"q": "%"}).json()["total"] == 1
    assert c.get("/api/optimization", headers=A, params={"status": "running"}).json()["total"] == 0
    page = c.get("/api/optimization", headers=A, params={"limit": 2, "offset": 2}).json()
    assert page["total"] == 3 and names(c.get("/api/optimization", headers=A,
                                              params={"limit": 2, "offset": 2})) == ["acme-alpha"]
    asc = c.get("/api/optimization", headers=A, params={"sort": "name", "order": "asc"})
    assert names(asc) == sorted(names(asc))
    assert c.get("/api/optimization", headers=A, params={"sort": "spec"}).status_code == 422
    assert c.get("/api/optimization", headers=A, params={"limit": 500}).status_code == 422


def test_platform_admin_sees_every_tenant_and_anonymous_is_refused(env):
    assert env.c.get("/api/optimization").status_code == 401
    everything = env.c.get("/api/optimization", headers=h(env.keys.boot), params={"limit": 200})
    assert everything.json()["total"] >= 4
    assert {i["tenant_id"] for i in everything.json()["items"]} >= {"acme", "globex"}
    # a tenant *admin* is not a platform admin
    assert env.ids["b1"] not in {i["id"] for i in env.c.get(
        "/api/optimization", headers=h(env.keys.admin_a)).json()["items"]}
