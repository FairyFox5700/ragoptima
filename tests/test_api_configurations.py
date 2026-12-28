"""Phase 3 API: parameters, constraints, registry import/export, configuration snapshots."""

from __future__ import annotations

import uuid

import yaml

from tests.test_blackbox_adapter import ok_handler, spec_dict


def uid() -> str:
    return uuid.uuid4().hex[:8]


def make_app(b, **over):
    b.server.handler = ok_handler
    return b.client.post("/api/applications", json={"name": f"cfg-{uid()}", "type": "blackbox_http",
                                                    "spec": spec_dict(b.server.url, **over)}).json()


def custom_param(pid, **over):
    d = {"id": pid, "display_name": pid.title(), "category": "custom", "type": "int", "default": 3,
         "minimum": 1, "maximum": 9, "step": 1}
    d.update(over)
    return d


# --- parameters ------------------------------------------------------------------------------


def test_parameter_listing_default_order_is_dependency_order_and_paginated(backend):
    r = backend.client.get("/api/configurations/parameters")
    assert r.status_code == 200
    b = r.json()
    assert b["total"] >= 13 and b["sort"] == "dependency_order" and b["limit"] == 50
    ids = [p["id"] for p in b["items"]]
    assert ids.index("retrieval_strategy") < ids.index("bm25_weight")
    assert ids.index("reranker_enabled") < ids.index("reranker_candidate_pool")
    assert "document_processing" in b["categories"]
    bm = next(p for p in b["items"] if p["id"] == "bm25_weight")
    assert bm["source"] == "builtin" and bm["depends_on"] == {"retrieval_strategy": ["hybrid"]}
    page = backend.client.get("/api/configurations/parameters", params={"limit": 3, "offset": 2}).json()
    assert len(page["items"]) == 3 and page["offset"] == 2


def test_parameter_filters_and_sorting(backend):
    c = backend.client
    gen = c.get("/api/configurations/parameters", params={"category": "generation", "sort": "id"}).json()
    assert {p["category"] for p in gen["items"]} == {"generation"}
    assert [p["id"] for p in gen["items"]] == sorted(p["id"] for p in gen["items"])
    re = c.get("/api/configurations/parameters", params={"requires_reindex": True}).json()
    assert {"chunk_size", "embedding_model"} <= {p["id"] for p in re["items"]}
    assert c.get("/api/configurations/parameters", params={"type": "bool"}).json()["total"] == 1
    assert c.get("/api/configurations/parameters", params={"q": "chunk"}).json()["total"] >= 3
    desc = c.get("/api/configurations/parameters", params={"sort": "id", "order": "desc"}).json()
    assert [p["id"] for p in desc["items"]] == sorted((p["id"] for p in desc["items"]), reverse=True)
    bad = c.get("/api/configurations/parameters", params={"sort": "nonsense"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_sort"
    assert c.get("/api/configurations/parameters", params={"source": "alien"}).status_code == 422


def test_parameter_listing_can_be_restricted_to_what_an_application_supports(backend):
    app = make_app(backend)
    r = backend.client.get("/api/configurations/parameters", params={"application_id": app["id"]}).json()
    assert {p["id"] for p in r["items"]} == {"top_k", "retrieval_strategy", "bm25_weight", "chunk_size"}


def test_get_parameter_includes_dependents_and_constraints(backend):
    p = backend.client.get("/api/configurations/parameters/retrieval_strategy").json()
    assert p["dependents"] == ["bm25_weight"] and p["type"] == "categorical"
    ch = backend.client.get("/api/configurations/parameters/chunk_size").json()
    assert "overlap_lt_chunk_size" in ch["constraints"] and ch["requires_reindex"] is True
    assert ch["grid_size_hint"] == 19
    assert backend.client.get("/api/configurations/parameters/nope").status_code == 404


def test_custom_parameter_lifecycle_with_dependency_validation(backend):
    c = backend.client
    pid = f"fanout_{uid()}"
    r = c.post("/api/configurations/parameters", json=custom_param(pid))
    assert r.status_code == 201, r.text
    assert r.json()["source"] == "custom" and r.json()["usage"] == {}
    assert c.get("/api/configurations/parameters", params={"source": "custom"}).json()["total"] >= 1
    # collisions and read-only built-ins
    assert c.post("/api/configurations/parameters", json=custom_param(pid)).status_code == 409
    ro = c.post("/api/configurations/parameters", json=custom_param("top_k"))
    assert ro.status_code == 409 and ro.json()["error"]["code"] == "read_only"
    for method in ("put", "delete"):
        res = getattr(c, method)("/api/configurations/parameters/top_k",
                                 **({"json": custom_param("top_k")} if method == "put" else {}))
        assert res.status_code == 409 and res.json()["error"]["code"] == "read_only"
    # invalid definitions
    assert c.post("/api/configurations/parameters", json=custom_param("BAD ID")).status_code == 422
    assert c.post("/api/configurations/parameters", json=custom_param("x1", default=99)).status_code == 422
    unknown_dep = c.post("/api/configurations/parameters",
                         json=custom_param("x2", depends_on={"ghost": [1]}))
    assert unknown_dep.status_code == 422 and "ghost" in unknown_dep.json()["error"]["message"]
    bad_val = c.post("/api/configurations/parameters",
                     json=custom_param("x3", depends_on={"retrieval_strategy": ["quantum"]}))
    assert bad_val.status_code == 422 and "not a valid value" in bad_val.json()["error"]["message"]
    # a dependent custom parameter
    dep = c.post("/api/configurations/parameters",
                 json=custom_param(f"dep_{uid()}", depends_on={pid: [5]}))
    assert dep.status_code == 201
    # cannot delete a parameter others depend on
    d = c.delete(f"/api/configurations/parameters/{pid}")
    assert d.status_code == 409 and d.json()["error"]["code"] == "in_use"
    assert dep.json()["id"] in d.json()["error"]["details"]["dependents"]
    # cosmetic update ok; incompatible update ok while unused
    cos = c.put(f"/api/configurations/parameters/{pid}", json=custom_param(pid, display_name="Renamed"))
    assert cos.status_code == 200 and cos.json()["display_name"] == "Renamed"
    # use it in a configuration -> becomes immutable except cosmetics
    cfg = c.post("/api/configurations", json={"values": {pid: 4}})
    assert cfg.status_code == 201 and cfg.json()["values"][pid] == 4
    inc = c.put(f"/api/configurations/parameters/{pid}", json=custom_param(pid, maximum=20))
    assert inc.status_code == 409 and inc.json()["error"]["code"] == "in_use"
    assert "maximum" in inc.json()["error"]["details"]["changed"]
    assert c.put(f"/api/configurations/parameters/{pid}",
                 json=custom_param(pid, description="new text")).status_code == 200
    assert c.get(f"/api/configurations/parameters/{pid}").json()["usage"]["configurations"]
    assert c.delete(f"/api/configurations/parameters/{dep.json()['id']}").status_code == 204
    assert c.delete(f"/api/configurations/parameters/{pid}").status_code == 409  # still used by a config


def test_unused_custom_parameter_can_be_deleted_and_cycles_are_impossible(backend):
    c = backend.client
    pid = f"tmp_{uid()}"
    assert c.post("/api/configurations/parameters", json=custom_param(pid)).status_code == 201
    assert c.delete(f"/api/configurations/parameters/{pid}").status_code == 204
    assert c.get(f"/api/configurations/parameters/{pid}").status_code == 404
    a = f"cyc_{uid()}"
    c.post("/api/configurations/parameters", json=custom_param(a))
    r = c.put(f"/api/configurations/parameters/{a}", json=custom_param(a, depends_on={a: [3]}))
    assert r.status_code == 422 and "itself" in r.json()["error"]["message"]


def test_custom_parameters_are_used_by_validation_and_application_mappings(backend):
    c = backend.client
    pid = f"knob_{uid()}"
    c.post("/api/configurations/parameters", json=custom_param(pid))
    v = c.post("/api/configurations/validate", json={"values": {pid: 7}})
    assert v.json()["valid"] and v.json()["normalized"][pid] == 7
    assert not c.post("/api/configurations/validate", json={"values": {pid: 70}}).json()["valid"]
    app = make_app(backend, parameters={"top_k": {"path": "options.k"}, pid: {"path": "options.knob"}})
    assert "unknown parameter" not in str(app), app
    assert app["spec"]["parameters"][pid]["path"] == "options.knob"


# --- constraints -----------------------------------------------------------------------------


def test_constraints_list_create_delete(backend):
    c = backend.client
    cons = c.get("/api/configurations/constraints").json()
    builtin = {x["id"]: x for x in cons["items"]}
    assert builtin["overlap_lt_chunk_size"]["source"] == "builtin" and builtin["overlap_lt_chunk_size"]["exportable"]
    cid = f"cap_{uid()}"
    spec = {"id": cid, "message": "max_output_tokens must stay above 100 when temperature > 0.5",
            "kind": "ge", "left": "max_output_tokens", "right_value": 100,
            "when": {"retrieval_strategy": ["hybrid"]}}
    r = c.post("/api/configurations/constraints", json=spec)
    assert r.status_code == 201 and r.json()["source"] == "custom"
    # enforced by validation
    ok = c.post("/api/configurations/validate", json={"values": {"max_output_tokens": 64}})
    assert ok.json()["valid"]  # not applicable (dense)
    bad = c.post("/api/configurations/validate",
                 json={"values": {"max_output_tokens": 64, "retrieval_strategy": "hybrid"}}).json()
    assert not bad["valid"] and any(cid in e for e in bad["errors"])
    assert c.post("/api/configurations/constraints", json=spec).status_code == 409
    ro = c.delete("/api/configurations/constraints/overlap_lt_chunk_size")
    assert ro.status_code == 409 and ro.json()["error"]["code"] == "read_only"
    assert c.delete(f"/api/configurations/constraints/{cid}").status_code == 204
    assert c.delete(f"/api/configurations/constraints/{cid}").status_code == 404


def test_constraint_validation(backend):
    c = backend.client
    base = {"id": f"c_{uid()}", "message": "m", "kind": "lt", "left": "top_k", "right_value": 3}
    assert c.post("/api/configurations/constraints", json={**base, "kind": "exec"}).status_code == 422
    assert c.post("/api/configurations/constraints", json={**base, "left": "ghost"}).status_code == 422
    rejects_defaults = c.post("/api/configurations/constraints", json=base)  # default top_k=5 !< 3
    assert rejects_defaults.status_code == 422 and "default configuration" in rejects_defaults.json()["error"]["message"]
    assert c.post("/api/configurations/constraints", json={**base, "code": "x"}).status_code == 422


# --- registry import / export ----------------------------------------------------------------


def test_registry_export_json_yaml_and_raw(backend):
    c = backend.client
    j = c.get("/api/configurations/registry/export").json()
    assert j["format"] == "json" and "overlap_lt_chunk_size" in j["content"]
    y = c.get("/api/configurations/registry/export", params={"format": "yaml"}).json()
    doc = yaml.safe_load(y["content"])
    assert {p["id"] for p in doc["parameters"]} >= {"top_k", "chunk_size"}
    raw = c.get("/api/configurations/registry/export", params={"format": "yaml", "raw": True})
    assert raw.headers["content-type"].startswith("application/yaml")
    assert "attachment" in raw.headers["content-disposition"]
    custom = c.get("/api/configurations/registry/export", params={"source": "custom"}).json()
    ids = {p["id"] for p in yaml.safe_load(custom["content"] if False else custom["content"])["parameters"]} \
        if custom["format"] == "yaml" else {p["id"] for p in __import__("json").loads(custom["content"])["parameters"]}
    assert "top_k" not in ids


def test_registry_import_dry_run_create_and_rejections(backend):
    c = backend.client
    pid = f"imp_{uid()}"
    doc = {"parameters": [custom_param(pid)], "constraints": []}
    text = yaml.safe_dump(doc)
    dry = c.post("/api/configurations/registry/import", json={"content": text, "format": "yaml", "dry_run": True})
    assert dry.status_code == 200 and dry.json()["created_parameters"] == [pid]
    assert c.get(f"/api/configurations/parameters/{pid}").status_code == 404
    real = c.post("/api/configurations/registry/import", json={"content": text, "format": "yaml"})
    assert real.json()["created_parameters"] == [pid]
    assert c.get(f"/api/configurations/parameters/{pid}").status_code == 200
    again = c.post("/api/configurations/registry/import", json={"content": text}).json()
    assert again["created_parameters"] == [] and pid in again["skipped_unchanged"]
    full = c.get("/api/configurations/registry/export", params={"format": "json"}).json()["content"]
    assert c.post("/api/configurations/registry/import", json={"content": full}).status_code == 200  # roundtrip
    tampered = {"parameters": [custom_param("top_k", maximum=9)]}
    r = c.post("/api/configurations/registry/import", json={"content": yaml.safe_dump(tampered), "format": "yaml"})
    assert r.status_code == 422 and "built-in" in r.json()["error"]["message"]
    changed = {"parameters": [custom_param(pid, maximum=50)]}
    r2 = c.post("/api/configurations/registry/import", json={"content": yaml.safe_dump(changed), "format": "yaml"})
    assert r2.status_code == 422 and "already exists" in r2.json()["error"]["message"]
    for bad in ("a: &x [1]\nb: *x", "- 1", "{not yaml: [", '{"parameters": [{"id": "z"}]}'):
        assert c.post("/api/configurations/registry/import", json={"content": bad}).status_code == 422, bad
    evil = c.post("/api/configurations/registry/import",
                  json={"content": "parameters: !!python/object/apply:os.system ['id']", "format": "yaml"})
    assert evil.status_code == 422


# --- validation -----------------------------------------------------------------------------


def test_validate_reports_reindex_inactive_and_changes(backend):
    r = backend.client.post("/api/configurations/validate",
                            json={"values": {"chunk_size": 600, "bm25_weight": 0.7}}).json()
    assert r["valid"] and r["requires_reindex"] is True and r["reindex_parameters"] == ["chunk_size"]
    assert r["inactive_parameters"] == ["bm25_weight"] and r["normalized"]["bm25_weight"] == 0.5
    assert r["changed_parameters"]["chunk_size"] == {"from": 1000, "to": 600}
    assert r["warnings"]
    bad = backend.client.post("/api/configurations/validate",
                              json={"values": {"chunk_size": 200, "chunk_overlap": 250, "nope": 1}}).json()
    assert not bad["valid"] and any("unknown parameter" in e for e in bad["errors"])


def test_validate_against_application_capabilities(backend):
    app = make_app(backend)
    c = backend.client
    ok = c.post("/api/configurations/validate", json={"values": {"top_k": 9}, "application_id": app["id"]}).json()
    assert ok["valid"]
    bad = c.post("/api/configurations/validate",
                 json={"values": {"temperature": 0.5, "embedding_model": "sim-embed-large", "top_k": 4},
                       "application_id": app["id"]}).json()
    assert not bad["valid"]
    assert set(bad["unsupported_parameters"]) == {"temperature"} and bad["infrastructure_parameters"] == ["embedding_model"]
    assert any("no parameter mapping" in e for e in bad["errors"])
    assert c.post("/api/configurations/validate", json={"values": {}, "application_id": "nope"}).status_code == 404


def test_validate_with_baseline_configuration_id(backend):
    c = backend.client
    base = c.post("/api/configurations", json={"values": {"chunk_size": 600}}).json()
    same = c.post("/api/configurations/validate", json={"values": {"chunk_size": 600},
                                                          "baseline_config_id": base["config_id"]}).json()
    assert same["requires_reindex"] is False and same["changed_parameters"] == {}
    diff = c.post("/api/configurations/validate", json={"values": {"chunk_size": 800},
                                                          "baseline_config_id": base["config_id"]}).json()
    assert diff["requires_reindex"] is True
    assert c.post("/api/configurations/validate",
                  json={"values": {}, "baseline_config_id": "nope"}).status_code == 404


# --- snapshots --------------------------------------------------------------------------------


def test_create_get_and_derive_versions_with_history_and_diff(backend):
    c = backend.client
    v1 = c.post("/api/configurations", json={"values": {"top_k": 7}, "name": f"cfg-{uid()}",
                                              "tags": ["b", "a", "a"], "description": "first"})
    assert v1.status_code == 201, v1.text
    a = v1.json()
    assert a["version"] == 1 and a["parent_id"] is None and a["tags"] == ["a", "b"] and len(a["hash"]) == 64
    assert a["values"]["top_k"] == 7 and a["values"]["chunk_size"] == 1000  # normalized with defaults
    v2 = c.post(f"/api/configurations/{a['config_id']}/versions",
                json={"overrides": {"chunk_size": 800}, "name": "second"})
    assert v2.status_code == 201, v2.text
    b = v2.json()
    assert b["version"] == 2 and b["parent_id"] == a["config_id"] and b["tags"] == ["a", "b"]
    assert b["requires_reindex_vs_parent"] is True
    hist = c.get(f"/api/configurations/{b['config_id']}/history").json()
    assert [h["version"] for h in hist["items"]] == [1, 2]
    d = c.get(f"/api/configurations/{a['config_id']}/diff/{b['config_id']}").json()
    assert d["changes"] == {"chunk_size": {"baseline": 1000, "candidate": 800}} and d["requires_reindex"]
    assert c.get(f"/api/configurations/{a['config_id']}/diff/nope").status_code == 404
    assert c.get(f"/api/configurations/{a['config_id']}").json()["hash"] == a["hash"]


def test_invalid_configuration_is_rejected_with_the_full_report(backend):
    r = backend.client.post("/api/configurations", json={"values": {"chunk_size": 200, "chunk_overlap": 250}})
    assert r.status_code == 422
    e = r.json()["error"]
    assert e["code"] == "invalid_configuration" and e["details"]["report"]["errors"]
    assert backend.client.post("/api/configurations", json={"values": {}, "parent_id": "nope"}).status_code == 404
    assert backend.client.post("/api/configurations", json={"values": {}, "junk": 1}).status_code == 422


def test_configuration_for_application_is_capability_checked_and_normalizes_inactive_values(backend):
    app = make_app(backend)
    c = backend.client
    bad = c.post("/api/configurations", json={"values": {"temperature": 0.4}, "application_id": app["id"]})
    assert bad.status_code == 422 and "temperature" in bad.json()["error"]["message"]
    ok = c.post("/api/configurations", json={"values": {"top_k": 3, "bm25_weight": 0.9},
                                              "application_id": app["id"], "name": f"n-{uid()}"})
    assert ok.status_code == 201 and ok.json()["values"]["bm25_weight"] == 0.5
    assert ok.json()["warnings"] and ok.json()["application_id"] == app["id"]


def test_configuration_listing_filters_sort_and_pagination(backend):
    c = backend.client
    app = make_app(backend)
    tag = f"t{uid()}"
    ids = []
    for k in (2, 4, 6):
        r = c.post("/api/configurations", json={"values": {"top_k": k}, "name": f"list-{k}",
                                                 "application_id": app["id"], "tags": [tag]})
        ids.append(r.json()["config_id"])
    page = c.get("/api/configurations", params={"application_id": app["id"], "limit": 2}).json()
    assert page["total"] == 3 and len(page["items"]) == 2 and page["sort"] == "created_at"
    assert page["items"][0]["created_at"] >= page["items"][1]["created_at"]  # newest first by default
    by_name = c.get("/api/configurations", params={"tag": tag, "sort": "name", "order": "asc"}).json()
    assert [i["name"] for i in by_name["items"]] == ["list-2", "list-4", "list-6"]
    assert c.get("/api/configurations", params={"name": "list-4"}).json()["total"] >= 1
    h = c.get(f"/api/configurations/{ids[0]}").json()["hash"]
    assert [i["config_id"] for i in c.get("/api/configurations", params={"hash": h}).json()["items"]][0] in ids
    child = c.post(f"/api/configurations/{ids[0]}/versions", json={"overrides": {"top_k": 3}}).json()
    assert [i["config_id"] for i in c.get("/api/configurations", params={"parent_id": ids[0]}).json()["items"]] == [child["config_id"]]
    bad = c.get("/api/configurations", params={"sort": "values"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_sort"


def test_patch_metadata_does_not_touch_the_immutable_snapshot(backend):
    c = backend.client
    a = c.post("/api/configurations", json={"values": {"top_k": 11}}).json()
    r = c.patch(f"/api/configurations/{a['config_id']}", json={"name": "renamed", "tags": ["x"]})
    assert r.status_code == 200 and r.json()["name"] == "renamed" and r.json()["tags"] == ["x"]
    assert r.json()["hash"] == a["hash"] and r.json()["values"] == a["values"]
    assert c.patch("/api/configurations/nope", json={"name": "x"}).status_code == 404


def test_configuration_export_and_import_roundtrip_json_and_yaml(backend):
    c = backend.client
    a = c.post("/api/configurations", json={"values": {"top_k": 13, "retrieval_strategy": "hybrid",
                                                         "bm25_weight": 0.35}}).json()
    for fmt in ("json", "yaml"):
        ex = c.get(f"/api/configurations/{a['config_id']}/export", params={"format": fmt}).json()
        assert ex["format"] == fmt
        imp = c.post("/api/configurations/import", json={"content": ex["content"], "format": fmt,
                                                           "name": f"imported-{fmt}"})
        assert imp.status_code == 201, imp.text
        got = imp.json()
        assert got["values"] == a["values"] and got["hash"] == a["hash"]
        assert got["config_id"] != a["config_id"] and got["name"] == f"imported-{fmt}"
    bare = c.post("/api/configurations/import", json={"content": "top_k: 4\ntemperature: 0.3\n"})
    assert bare.status_code == 201 and bare.json()["values"]["temperature"] == 0.3
    raw = c.get(f"/api/configurations/{a['config_id']}/export", params={"format": "yaml", "raw": True})
    assert raw.headers["content-type"].startswith("application/yaml") and "top_k" in raw.text
    for bad in ("top_k: 500", "not: [valid", "- 1\n- 2", "top_k: &a 1\nx: *a"):
        assert c.post("/api/configurations/import", json={"content": bad}).status_code == 422, bad
    assert c.get("/api/configurations/nope/export").status_code == 404
