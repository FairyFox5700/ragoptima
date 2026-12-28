"""Phase 3 API: search spaces - versioned CRUD, validation/analysis, import/export."""

from __future__ import annotations

import json
import uuid

import yaml

from tests.test_blackbox_adapter import ok_handler, spec_dict


def uid() -> str:
    return uuid.uuid4().hex[:8]


def make_app(b, **over):
    b.server.handler = ok_handler
    return b.client.post("/api/applications", json={"name": f"ss-{uid()}", "type": "blackbox_http",
                                                    "spec": spec_dict(b.server.url, **over)}).json()


DEF = {"parameters": {"top_k": {"minimum": 2, "maximum": 8}, "retrieval_strategy": None,
                      "bm25_weight": {"minimum": 0.2, "maximum": 0.8}}, "grid_points": 3}


def create(b, name=None, **kw):
    body = {"name": name or f"space-{uid()}", "definition": DEF, **kw}
    return b.client.post("/api/search-spaces", json=body)


def test_demo_search_space_is_seeded_and_analysed(backend):
    page = backend.client.get("/api/search-spaces", params={"q": "demo-legal"}).json()
    assert page["total"] == 1
    sp = backend.client.get(f"/api/search-spaces/{page['items'][0]['id']}").json()
    assert sp["application_id"] == "demo" and sp["version"] == 1
    a = sp["analysis"]
    assert a["valid"] and a["dimensions"] >= 10 and "chunk_size" in a["reindex_parameters"]
    assert a["parameters"][0]["id"]


def test_create_returns_analysis_with_grid_size_reindex_and_warnings(backend):
    r = create(backend, definition={"parameters": {"top_k": {"minimum": 2, "maximum": 4},
                                                    "chunk_size": {"minimum": 400, "maximum": 800}},
                                    "grid_points": 3})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["version"] == 1 and b["current_version"] == 1 and len(b["content_hash"]) == 64
    assert b["analysis"]["estimated_grid_size"] == 9 and b["analysis"]["reindex_parameters"] == ["chunk_size"]
    assert any("re-index" in w.lower() for w in b["analysis"]["warnings"])


def test_invalid_search_spaces_are_rejected_with_the_analysis(backend):
    c = backend.client
    cases = {
        "unknown": {"parameters": {"warp_drive": None}},
        "range": {"parameters": {"top_k": {"minimum": 0, "maximum": 99}}},
        "grid": {"parameters": {"chunk_size": {"minimum": 310, "maximum": 390}}},
        "empty": {"parameters": {}},
        "dup": {"parameters": {"retrieval_strategy": {"choices": ["dense", "dense"]}}},
    }
    for name, definition in cases.items():
        r = c.post("/api/search-spaces", json={"name": f"bad-{name}-{uid()}", "definition": definition})
        assert r.status_code == 422, (name, r.text)
        e = r.json()["error"]
        assert e["code"] == "invalid_search_space" and e["details"]["analysis"]["errors"], name


def test_strict_field_validation_instead_of_silently_dropping(backend):
    c = backend.client
    r = c.post("/api/search-spaces", json={"name": f"x-{uid()}", "definition": {"parameters": {"top_k": None}, "evil": 1}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_search_space"
    r = c.post("/api/search-spaces", json={"name": f"x-{uid()}", "definition": {"parameters": {"top_k": {"minimum": 1, "script": "x"}}}})
    assert r.status_code == 422 and "script" in r.json()["error"]["message"]
    assert c.post("/api/search-spaces", json={"name": "n", "definition": DEF, "junk": 1}).status_code == 422


def test_capability_validation_against_an_application(backend):
    app = make_app(backend)
    c = backend.client
    ok = create(backend, application_id=app["id"])
    assert ok.status_code == 201, ok.text
    for definition, frag in (
            ({"parameters": {"temperature": None}}, "not supported"),
            ({"parameters": {"embedding_model": None}}, "infrastructure"),
            ({"parameters": {"top_k": None, "reranker_enabled": None}}, "not supported")):
        r = c.post("/api/search-spaces", json={"name": f"cap-{uid()}", "application_id": app["id"],
                                               "definition": definition})
        assert r.status_code == 422, definition
        assert any(frag in e for e in r.json()["error"]["details"]["analysis"]["errors"]), definition
    assert c.post("/api/search-spaces", json={"name": f"cap-{uid()}", "application_id": "nope",
                                              "definition": DEF}).status_code == 404


def test_validate_endpoint_does_not_persist_and_warns_about_inert_parameters(backend):
    c = backend.client
    before = c.get("/api/search-spaces").json()["total"]
    r = c.post("/api/search-spaces/validate", json={"definition": {"parameters": {"bm25_weight": None, "top_k": None}}})
    assert r.status_code == 200
    a = r.json()
    assert a["valid"] and any("never be active" in w for w in a["warnings"])
    ok = c.post("/api/search-spaces/validate", json={"definition": {"parameters": {
        "bm25_weight": None, "retrieval_strategy": None}}}).json()
    assert not any("never be active" in w for w in ok["warnings"])
    hybrid = c.post("/api/search-spaces/validate", json={
        "definition": {"parameters": {"bm25_weight": None}}, "base": {"retrieval_strategy": "hybrid"}}).json()
    assert not any("never be active" in w for w in hybrid["warnings"])
    bad = c.post("/api/search-spaces/validate", json={"definition": {"parameters": {"ghost": None}}}).json()
    assert bad["valid"] is False
    assert c.get("/api/search-spaces").json()["total"] == before


def test_duplicate_names_conflict(backend):
    n = f"dup-{uid()}"
    assert create(backend, name=n).status_code == 201
    r = create(backend, name=n)
    assert r.status_code == 409 and r.json()["error"]["code"] == "duplicate_name"


def test_updates_create_immutable_versions_and_metadata_changes_do_not(backend):
    c = backend.client
    sp = create(backend).json()
    sid = sp["id"]
    new_def = {"parameters": {"top_k": {"minimum": 3, "maximum": 9}}, "grid_points": 4}
    v2 = c.put(f"/api/search-spaces/{sid}", json={"definition": new_def, "note": "narrower"})
    assert v2.status_code == 200, v2.text
    assert v2.json()["version"] == 2 and v2.json()["current_version"] == 2 and v2.json()["note"] == "narrower"
    same = c.put(f"/api/search-spaces/{sid}", json={"definition": new_def, "description": "only meta"})
    assert same.json()["current_version"] == 2 and same.json()["description"] == "only meta"
    versions = c.get(f"/api/search-spaces/{sid}/versions").json()
    assert [v["version"] for v in versions["items"]] == [1, 2] and versions["items"][1]["note"] == "narrower"
    old = c.get(f"/api/search-spaces/{sid}", params={"version": 1}).json()
    assert old["definition"]["parameters"]["top_k"] == {"minimum": 2.0, "maximum": 8.0, "choices": None}
    assert old["version"] == 1 and old["current_version"] == 2
    assert c.get(f"/api/search-spaces/{sid}", params={"version": 9}).status_code == 404
    # invalid update leaves the space untouched
    bad = c.put(f"/api/search-spaces/{sid}", json={"definition": {"parameters": {"ghost": None}}})
    assert bad.status_code == 422
    assert c.get(f"/api/search-spaces/{sid}").json()["current_version"] == 2
    # rename + link/unlink application
    app = make_app(backend)
    linked = c.put(f"/api/search-spaces/{sid}", json={"name": f"ren-{uid()}", "application_id": app["id"]})
    assert linked.json()["application_id"] == app["id"]
    unlinked = c.put(f"/api/search-spaces/{sid}", json={"clear_application": True})
    assert unlinked.json()["application_id"] is None


def test_update_validates_against_the_linked_application(backend):
    app = make_app(backend)
    sp = create(backend, application_id=app["id"]).json()
    r = backend.client.put(f"/api/search-spaces/{sp['id']}", json={"definition": {"parameters": {"temperature": None}}})
    assert r.status_code == 422 and "not supported" in r.json()["error"]["message"]


def test_delete_and_unknown(backend):
    c = backend.client
    sid = create(backend).json()["id"]
    assert c.delete(f"/api/search-spaces/{sid}").status_code == 204
    for r in (c.get(f"/api/search-spaces/{sid}"), c.delete(f"/api/search-spaces/{sid}"),
              c.put(f"/api/search-spaces/{sid}", json={"name": "x"}),
              c.get(f"/api/search-spaces/{sid}/versions"), c.get(f"/api/search-spaces/{sid}/export")):
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_export_import_roundtrip_json_and_yaml_preserves_content_hash(backend):
    c = backend.client
    sp = create(backend, name=f"rt-{uid()}", description="round trip").json()
    for fmt in ("json", "yaml"):
        ex = c.get(f"/api/search-spaces/{sp['id']}/export", params={"format": fmt}).json()
        doc = json.loads(ex["content"]) if fmt == "json" else yaml.safe_load(ex["content"])
        assert doc["name"] == sp["name"] and doc["search_space"]["parameters"]["top_k"]["minimum"] == 2
        imp = c.post("/api/search-spaces/import", json={"content": ex["content"], "format": fmt,
                                                          "name": f"imp-{fmt}-{uid()}"})
        assert imp.status_code == 201, imp.text
        assert imp.json()["content_hash"] == sp["content_hash"] and imp.json()["description"] == "round trip"
        assert imp.json()["note"] == "imported"
    raw = c.get(f"/api/search-spaces/{sp['id']}/export", params={"raw": True})
    assert raw.headers["content-type"].startswith("application/yaml")  # yaml is the default here
    v = c.get(f"/api/search-spaces/{sp['id']}/export", params={"version": 1, "format": "json"})
    assert v.status_code == 200


def test_import_rejections(backend):
    c = backend.client
    nameless = c.post("/api/search-spaces/import", json={"content": json.dumps({"parameters": {"top_k": None}})})
    assert nameless.status_code == 422 and nameless.json()["error"]["code"] == "name_required"
    named = c.post("/api/search-spaces/import", json={"content": json.dumps({"parameters": {"top_k": None}}),
                                                       "name": f"bare-{uid()}"})
    assert named.status_code == 201
    for bad in ("{broken", "- a", json.dumps({"search_space": {"parameters": {"top_k": {"minimum": 1, "x": 2}}}}),
                json.dumps({"search_space": {"parameters": {"ghost": None}}, "name": "g"}),
                json.dumps({"search_space": {"parameters": {"top_k": None}}, "surprise": 1}),
                "a: &x 1\nb: *x"):
        r = c.post("/api/search-spaces/import", json={"content": bad, "name": f"b-{uid()}"})
        assert r.status_code == 422, bad


def test_listing_filter_sort_pagination(backend):
    c = backend.client
    app = make_app(backend)
    names = [f"zz-sp-{i}" for i in range(4)]
    for n in names:
        assert create(backend, name=n, application_id=app["id"] if n.endswith("0") else None).status_code == 201
    page = c.get("/api/search-spaces", params={"q": "zz-sp", "sort": "name", "limit": 2, "offset": 1}).json()
    assert page["total"] == 4 and [i["name"] for i in page["items"]] == names[1:3]
    assert [i["name"] for i in c.get("/api/search-spaces", params={"application_id": app["id"]}).json()["items"]] == [names[0]]
    newest = c.get("/api/search-spaces", params={"q": "zz-sp"}).json()
    assert newest["sort"] == "updated_at" and [i["name"] for i in newest["items"]][0] == names[-1]
    bad = c.get("/api/search-spaces", params={"sort": "definition"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_sort"


def test_stored_space_is_directly_usable_by_the_optimizer_api(backend):
    c = backend.client
    sp = create(backend, definition={"parameters": {"top_k": {"minimum": 2, "maximum": 5}}}, application_id="demo").json()
    stored = c.get(f"/api/search-spaces/{sp['id']}").json()["definition"]
    r = c.post("/api/optimization/start", json={"name": "from-stored", "algorithm": "random", "max_trials": 2,
                                                  "seed": 1, "search_space": stored})
    assert r.status_code == 200, r.text
    assert r.json()["n_trials"] == 2
