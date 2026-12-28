"""Phase 2 API: applications, connectors, connection tests, capabilities (real local HTTP server)."""

from __future__ import annotations

import sys
import uuid

import pytest

from ragoptima.adapters.registry import ExtensionFactory
from ragoptima.api.app import AppOverrides
from tests.conftest import build_backend
from tests.support.http_server import Recorded, Reply
from tests.test_blackbox_adapter import OK_BODY, SECRET, ok_handler, spec_dict


def new_name() -> str:
    return f"app-{uuid.uuid4().hex[:8]}"


def create_app_via_api(b, name=None, **over):
    b.server.handler = ok_handler
    body = {"name": name or new_name(), "type": "blackbox_http", "spec": spec_dict(b.server.url, **over)}
    return b.client.post("/api/applications", json=body)


# --- types & demo --------------------------------------------------------------------------


def test_connector_types_list_native_and_optional_adapters(backend):
    r = backend.client.get("/api/connectors/types")
    assert r.status_code == 200
    body = r.json()
    keys = {t["key"]: t for t in body["items"]}
    assert set(keys) == {"synthetic", "blackbox_http", "langchain", "llamaindex"}
    assert keys["blackbox_http"]["native"] is True and keys["langchain"]["extra"] == "langchain"
    assert "cannot loosen" in body["note"]


def test_demo_application_is_listed_read_only_and_has_capabilities(backend):
    c = backend.client
    apps = c.get("/api/applications", params={"builtin": True}).json()
    assert [a["id"] for a in apps["items"]] == ["demo"]
    assert c.get("/api/applications/demo").json()["type"] == "synthetic"
    for r in (c.put("/api/applications/demo", json={"description": "x"}), c.delete("/api/applications/demo")):
        assert r.status_code == 409 and r.json()["error"]["code"] == "read_only"
    caps = c.get("/api/applications/demo/capabilities").json()["capabilities"]
    assert caps["simulated"] is True and "top_k" in caps["supported_parameters"]
    t = c.post("/api/applications/demo/test-connection", json={"query": "What is the notice period?"})
    assert t.status_code == 200 and t.json()["ok"] and t.json()["sample"]["simulated"] is True


def test_legacy_demo_capabilities_endpoint_still_works(backend):
    assert backend.client.get("/api/application/capabilities").json()["simulated"] is True


# --- create / validate -----------------------------------------------------------------------


def test_create_blackbox_application_stores_only_secret_references(backend):
    r = create_app_via_api(backend)
    assert r.status_code == 201, r.text
    app = r.json()
    assert app["type"] == "blackbox_http" and app["version"] == 1 and app["builtin"] is False
    assert app["spec"]["auth"]["secret_ref"] == "env:TEST_RAG_KEY"
    assert SECRET not in r.text
    got = backend.client.get(f"/api/applications/{app['id']}")
    assert got.json()["spec"] == app["spec"]
    dup = backend.client.post("/api/applications", json={"name": app["name"], "type": "blackbox_http",
                                                         "spec": spec_dict(backend.server.url)})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "duplicate_name"


@pytest.mark.parametrize("mutation,code", [
    ({"script": "os.system('x')"}, "invalid_connector_spec"),
    ({"auth": {"type": "bearer", "secret": "sk-live"}}, "invalid_connector_spec"),
    ({"parameters": {"ghost": {"path": "g"}}}, "invalid_connector_spec"),
    ({"parameters": {"reranker_candidate_pool": {"path": "p"}}}, "invalid_connector_spec"),
    ({"headers": {"X-Api-Key": "sk-live"}}, "invalid_connector_spec"),
])
def test_invalid_specs_are_rejected_with_structured_errors(backend, mutation, code):
    r = create_app_via_api(backend, **mutation)
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == code and r.json()["error"]["message"]


def test_unknown_type_and_non_configurable_type_are_rejected(backend):
    for t, code in (("nope", "unknown_type"), ("synthetic", "type_not_configurable")):
        r = backend.client.post("/api/applications", json={"name": new_name(), "type": t, "spec": {}})
        assert r.status_code == 422 and r.json()["error"]["code"] == code


def test_unknown_body_fields_rejected(backend):
    r = backend.client.post("/api/applications", json={"name": new_name(), "spec": {}, "extra": 1})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


def test_strict_egress_policy_blocks_private_and_metadata_targets_at_save_time(strict_backend):
    c = strict_backend.client
    for url, frag in (("https://127.0.0.1", "loopback"), ("https://169.254.169.254", "metadata"),
                      ("https://10.0.0.5", "private"), ("http://example.com", "https"),
                      ("https://metadata.google.internal", "metadata"), ("https://localhost", "local")):
        spec = spec_dict(url)
        r = c.post("/api/applications", json={"name": new_name(), "type": "blackbox_http", "spec": spec})
        assert r.status_code == 422, (url, r.text)
        assert r.json()["error"]["code"] == "egress_blocked" and frag in r.json()["error"]["message"], url


def test_validate_endpoint_returns_normalized_spec_capabilities_and_warnings(backend):
    spec = spec_dict(backend.server.url)
    spec.pop("health")
    r = backend.client.post("/api/connectors/validate", json={"type": "blackbox_http", "spec": spec})
    assert r.status_code == 200
    b = r.json()
    assert b["valid"] and b["normalized"]["kind"] == "blackbox_http"
    assert "top_k" in b["capabilities"]["supported_parameters"]
    assert any("health endpoint" in w for w in b["warnings"])
    assert any("capability discovery" in w for w in b["warnings"])
    assert backend.server.requests == [] or all(rq.path != "/api/v1/query" for rq in backend.server.requests)


# --- connection test ---------------------------------------------------------------------


def test_test_connection_runs_each_step_and_persists_the_result(backend):
    app = create_app_via_api(backend).json()
    backend.server.requests.clear()
    r = backend.client.post(f"/api/applications/{app['id']}/test-connection",
                            json={"query": "notice period?"})
    assert r.status_code == 200
    res = r.json()
    assert res["ok"] is True, res
    assert [s["step"] for s in res["steps"]] == ["definition", "egress_policy", "credentials",
                                                  "capability_discovery", "health", "sample_query"]
    assert all(s["ok"] for s in res["steps"])
    s = res["sample"]
    assert s["n_documents"] == 2 and s["latency_source"] == "application_reported"
    assert SECRET not in r.text
    got = backend.client.get(f"/api/applications/{app['id']}").json()
    assert got["last_test"]["ok"] is True and got["last_test_at"]
    q = [rq for rq in backend.server.requests if rq.path == "/api/v1/query"]
    assert len(q) == 1 and q[0].json["input"]["question"] == "notice period?"


def test_test_connection_without_query_does_not_call_the_query_endpoint(backend):
    app = create_app_via_api(backend).json()
    backend.server.requests.clear()
    res = backend.client.post(f"/api/applications/{app['id']}/test-connection").json()
    assert res["ok"] and "sample_query" not in [s["step"] for s in res["steps"]]
    assert [rq.path for rq in backend.server.requests] == ["/api/health"]


def test_test_connection_reports_failures_per_step(backend):
    app = create_app_via_api(backend, retries={"max_retries": 0}).json()
    backend.server.handler = lambda rec: Reply(status=500, body={"e": "boom"})
    res = backend.client.post(f"/api/applications/{app['id']}/test-connection",
                              json={"query": "q"}).json()
    assert res["ok"] is False
    failed = [s for s in res["steps"] if not s["ok"]]
    assert [s["step"] for s in failed] == ["health"] and "HTTP 500" in failed[0]["detail"]
    backend.server.handler = lambda rec: (Reply(body={"status": "ok"}) if rec.path.endswith("/health")
                                          else Reply(status=400, body={"error": "bad " + rec.headers.get("authorization", "")}))
    res2 = backend.client.post(f"/api/applications/{app['id']}/test-connection",
                               json={"query": "q"}).json()
    assert res2["ok"] is False and res2["steps"][-1]["step"] == "sample_query"
    assert "HTTP 400" in res2["steps"][-1]["detail"] and SECRET not in str(res2)
    assert backend.client.get(f"/api/applications/{app['id']}").json()["last_test"]["ok"] is False


def test_test_connection_missing_secret_fails_at_credentials_without_leak(backend):
    r = create_app_via_api(backend, auth={"type": "bearer", "secret_ref": "env:NOT_SET_ANYWHERE"})
    app = r.json()
    res = backend.client.post(f"/api/applications/{app['id']}/test-connection").json()
    cred = next(s for s in res["steps"] if s["step"] == "credentials")
    assert not cred["ok"] and "NOT_SET_ANYWHERE" in cred["detail"]
    assert [s["step"] for s in res["steps"]][-1] == "credentials"


def test_test_connection_ssrf_blocked_by_policy_at_runtime():
    # Allow saving a hostname (no DNS at save time) that resolves to a private address at test time.
    from ragoptima.api.app import AppOverrides

    ov = AppOverrides(resolver=lambda host, port: ["10.1.2.3"])
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        for b in build_backend(Path(d), local_egress=False, overrides=ov):
            spec = spec_dict("https://rag.example.com")
            app = b.client.post("/api/applications", json={"name": "dns", "type": "blackbox_http",
                                                           "spec": spec}).json()
            res = b.client.post(f"/api/applications/{app['id']}/test-connection").json()
            step = next(s for s in res["steps"] if s["step"] == "egress_policy")
            assert not step["ok"] and step["error_code"] == "ssrf_blocked" and "private" in step["detail"]
            assert b.server.requests == []


def test_unreachable_application_reports_connect_failure(backend):
    from tests.support.http_server import LocalServer

    dead = LocalServer().start()
    url = dead.url
    dead.stop()
    r = backend.client.post("/api/applications", json={
        "name": new_name(), "type": "blackbox_http",
        "spec": spec_dict(url, retries={"max_retries": 0})})
    res = backend.client.post(f"/api/applications/{r.json()['id']}/test-connection").json()
    h = next(s for s in res["steps"] if s["step"] == "health")
    assert not h["ok"] and "could not connect" in h["detail"]


# --- capabilities / preview -----------------------------------------------------------------


def test_capabilities_static_and_live_with_discovery(backend):
    def handler(rec: Recorded) -> Reply:
        if rec.path == "/api/capabilities":
            return Reply(body={"caps": {"params": ["top_k", "retrieval_strategy", "bm25_weight"]}})
        return ok_handler(rec)

    backend.server.handler = handler
    spec = spec_dict(backend.server.url, discovery={"path": "/capabilities",
                                                    "supported_parameters_path": "caps.params"})
    app = backend.client.post("/api/applications", json={"name": new_name(), "type": "blackbox_http",
                                                         "spec": spec}).json()
    static = backend.client.get(f"/api/applications/{app['id']}/capabilities").json()
    assert static["live"] is False and "chunk_size" in static["capabilities"]["supported_parameters"]
    live = backend.client.get(f"/api/applications/{app['id']}/capabilities", params={"live": True}).json()
    caps = live["capabilities"]
    assert live["live"] and "chunk_size" not in caps["supported_parameters"]
    assert "discovery" in caps["unsupported_reasons"]["chunk_size"]
    assert "temperature" in caps["unsupported_parameters"]
    assert caps["requires_infrastructure_change"] == ["embedding_model"]


def test_preview_request_shows_wire_format_without_sending_and_masks_credentials(backend):
    app = create_app_via_api(backend).json()
    backend.server.requests.clear()
    r = backend.client.post(f"/api/applications/{app['id']}/preview-request",
                            json={"query": "hello", "config": {"top_k": 8, "retrieval_strategy": "hybrid",
                                                               "bm25_weight": 0.3}})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["sent"] is False and p["method"] == "POST" and p["url"].endswith("/api/v1/query")
    assert p["body"]["input"]["question"] == "hello"
    assert p["body"]["options"] == {"stream": False, "k": 8, "mode": "mix"}
    assert p["query"] == {"alpha": "0.3"}
    assert p["headers"]["Authorization"] == "***" and SECRET not in r.text
    assert backend.server.requests == []
    bad = backend.client.post(f"/api/applications/{app['id']}/preview-request",
                              json={"query": "q", "config": {"temperature": 0.1}})
    assert bad.status_code == 422 and "temperature" in bad.json()["error"]["message"]
    demo = backend.client.post("/api/applications/demo/preview-request", json={"query": "q"})
    assert demo.status_code == 422 and demo.json()["error"]["code"] == "not_supported"


# --- update / delete / list ------------------------------------------------------------------


def test_update_bumps_version_clears_stale_test_and_warns_about_search_spaces(backend):
    app = create_app_via_api(backend).json()
    backend.client.post(f"/api/applications/{app['id']}/test-connection")
    sp = backend.client.post("/api/search-spaces", json={
        "name": new_name(), "application_id": app["id"],
        "definition": {"parameters": {"top_k": None, "chunk_size": None}}})
    assert sp.status_code == 201, sp.text
    spec = spec_dict(backend.server.url)
    del spec["parameters"]["chunk_size"]
    r = backend.client.put(f"/api/applications/{app['id']}", json={"spec": spec, "description": "v2"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == 2 and body["last_test"] is None and body["description"] == "v2"
    assert any("chunk_size" in w and "no longer valid" in w for w in body["warnings"])
    same = backend.client.put(f"/api/applications/{app['id']}", json={"spec": spec}).json()
    assert same["version"] == 2  # identical spec: no bump
    rename = backend.client.put(f"/api/applications/{app['id']}", json={"name": "renamed-" + app["id"][:6]})
    assert rename.json()["name"].startswith("renamed-")
    # in-use: the search space references this application
    d = backend.client.delete(f"/api/applications/{app['id']}")
    assert d.status_code == 409 and d.json()["error"]["code"] == "in_use"
    assert d.json()["error"]["details"]["references"]["search_spaces"] == 1
    backend.client.delete(f"/api/search-spaces/{sp.json()['id']}")
    assert backend.client.delete(f"/api/applications/{app['id']}").status_code == 204
    assert backend.client.get(f"/api/applications/{app['id']}").status_code == 404


def test_list_pagination_filter_and_sort(backend):
    names = [f"zz-list-{i}" for i in range(5)]
    for n in names:
        assert create_app_via_api(backend, name=n).status_code == 201
    c = backend.client
    page = c.get("/api/applications", params={"q": "zz-list", "sort": "name", "limit": 2, "offset": 1}).json()
    assert page["total"] == 5 and [a["name"] for a in page["items"]] == names[1:3]
    assert page["limit"] == 2 and page["offset"] == 1 and page["sort"] == "name"
    desc = c.get("/api/applications", params={"q": "zz-list", "sort": "name", "order": "desc"}).json()
    assert [a["name"] for a in desc["items"]] == names[::-1]
    assert c.get("/api/applications", params={"type": "blackbox_http", "q": "zz-list"}).json()["total"] == 5
    assert c.get("/api/applications", params={"type": "synthetic"}).json()["total"] == 1
    bad = c.get("/api/applications", params={"sort": "password"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_sort"
    assert "name" in bad.json()["error"]["details"]["allowed"]
    assert c.get("/api/applications", params={"limit": 0}).status_code == 422
    assert c.get("/api/applications", params={"limit": 1000}).status_code == 422
    assert c.get("/api/applications", params={"q": "%"}).json()["total"] == 0  # LIKE wildcards are escaped


def test_unknown_application_is_a_structured_404(backend):
    for method, path in (("get", "/api/applications/nope"), ("delete", "/api/applications/nope"),
                         ("post", "/api/applications/nope/test-connection"),
                         ("get", "/api/applications/nope/capabilities"),
                         ("get", "/api/applications/nope/baseline")):
        r = getattr(backend.client, method)(path)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", path


# --- extension adapters through the API ---------------------------------------------------------


def test_extension_application_requires_registered_factory_and_installed_extra(tmp_path, monkeypatch):
    pytest.importorskip("langchain_core")
    from langchain_core.runnables import RunnableLambda

    fac = ExtensionFactory(name="legal-chain", build=lambda cfg: RunnableLambda(lambda x: "ok " + str(cfg.get("top_k"))),
                           parameters=["top_k"], baseline={"top_k": 4})
    for b in build_backend(tmp_path, overrides=AppOverrides(extension_factories={"legal-chain": fac})):
        c = b.client
        good = c.post("/api/applications", json={"name": "lc", "type": "langchain", "spec": {
            "kind": "langchain", "factory": "legal-chain"}})
        assert good.status_code == 201, good.text
        res = c.post(f"/api/applications/{good.json()['id']}/test-connection", json={"query": "q"}).json()
        assert res["ok"] and res["sample"]["answer_preview"] == "ok 4"
        assert res["capabilities"]["supported_parameters"] == ["top_k"]

        bad = c.post("/api/applications", json={"name": "lc2", "type": "langchain", "spec": {
            "kind": "langchain", "factory": "os.system"}})
        assert bad.status_code == 201  # structurally valid; execution is refused
        r2 = c.post(f"/api/applications/{bad.json()['id']}/test-connection").json()
        assert not r2["ok"] and "cannot be supplied through the API" in r2["steps"][0]["detail"]

        code = c.post("/api/applications", json={"name": "lc3", "type": "langchain", "spec": {
            "kind": "langchain", "factory": "legal-chain", "code": "import os"}})
        assert code.status_code == 422

        monkeypatch.setitem(sys.modules, "langchain_core", None)
        r3 = c.post(f"/api/applications/{good.json()['id']}/test-connection").json()
        assert not r3["ok"] and "ragoptima[langchain]" in r3["steps"][0]["detail"]
        types = {t["key"]: t for t in c.get("/api/connectors/types").json()["items"]}
        assert types["langchain"]["available"] is False


# --- auth, limits ---------------------------------------------------------------------------


def test_api_key_protects_every_catalog_route(tmp_path):
    for b in build_backend(tmp_path, api_key="s3cret"):
        c = b.client
        for path in ("/api/applications", "/api/connectors/types", "/api/configurations",
                     "/api/configurations/parameters", "/api/search-spaces", "/api/datasets",
                     "/api/evaluators", "/api/metrics", "/api/baselines", "/api/audit"):
            assert c.get(path).status_code == 401, path
            assert c.get(path, headers={"X-API-Key": "s3cret"}).status_code == 200, path
        assert c.get("/health").status_code == 200


def test_oversized_bodies_are_rejected_with_413(tmp_path):
    for b in build_backend(tmp_path, max_body_bytes=1000):
        r = b.client.post("/api/datasets/import", json={"name": "x", "format": "json",
                                                          "content": "x" * 5000})
        assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"


def test_unknown_routes_and_methods_use_the_error_envelope(backend):
    r = backend.client.get("/api/nothing-here")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    r = backend.client.patch("/api/applications")
    assert r.status_code == 405 and r.json()["error"]["code"] == "method_not_allowed"


def test_ok_body_constant_is_used():
    assert OK_BODY["data"]["answer"]
