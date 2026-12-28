"""Connector secret resolution: ``env:NAME`` (kept) and ``conn:NAME#KEY`` (the tenant's own
encrypted connection settings). Plaintext must never leave the resolver: not in API responses,
test results, previews, audit events or errors; another tenant's settings are unreachable."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

from ragoptima.api.app import AppOverrides
from ragoptima.connectors.secrets import (
    EnvSecretResolver,
    SecretNotFoundError,
    TenantSecretResolver,
)
from ragoptima.connectors.spec import AuthConfig
from tests.support.fake_rag import SECRET, connector_spec, start_server
from tests.support.stack import h, running_stack

OTHER = "sk-globex-own-secret-987654"


@pytest.fixture
def env(tmp_path):
    server = start_server()
    try:
        ov = AppOverrides(secrets=EnvSecretResolver({
            "TEST_RAG_KEY": SECRET, "OTHER_KEY": SECRET,
            "RAGOPTIMA_ENCRYPTION_KEYS": "platform-master-key"}))
        with running_stack(tmp_path, overrides=ov) as st:
            yield SimpleNamespace(**vars(st), server=server)
    finally:
        server.stop()


def create_app(env, headers, ref):
    r = env.c.post("/api/applications", headers=headers, json={
        "name": f"a-{uuid.uuid4().hex[:8]}", "type": "blackbox_http",
        "spec": connector_spec(env.server.url, secret_ref=ref)})
    assert r.status_code == 201, r.text
    return r.json()


def put_settings(env, headers, secret=SECRET, name="rag-prod", field="api_key"):
    r = env.c.put(f"/api/connection-settings/{name}", headers=headers,
                  json={"kind": "http", "config": {"region": "eu"}, "secrets": {field: secret}})
    assert r.status_code == 200, r.text


def step(result, name):
    return next(s for s in result["steps"] if s["step"] == name)


def test_connection_settings_secret_reaches_the_wire_but_not_any_response(env):
    A = h(env.keys.admin_a)
    put_settings(env, A)
    app = create_app(env, A, "conn:rag-prod#api_key")
    t = env.c.post(f"/api/applications/{app['id']}/test-connection", headers=A,
                   json={"query": "indemnity arbitration clause 0 duties of party A0 under "
                                  "schedule 0"})
    body = t.json()
    assert t.status_code == 200 and body["ok"], body
    assert step(body, "credentials")["ok"] is True
    sent = [r for r in env.server.requests if r.path == "/api/v1/query"]
    assert sent and sent[-1].headers["authorization"] == f"Bearer {SECRET}"
    # nothing a client can read contains the plaintext
    preview = env.c.post(f"/api/applications/{app['id']}/preview-request", headers=A,
                         json={"query": "q"}).json()
    leaked = [
        t.text, json.dumps(preview), env.c.get(f"/api/applications/{app['id']}", headers=A).text,
        env.c.get("/api/applications", headers=A).text,
        env.c.get("/api/connection-settings/rag-prod", headers=A).text,
        env.c.get("/api/connection-settings", headers=A).text,
        env.c.get("/api/audit/events", headers=A, params={"limit": 500}).text,
        env.c.get("/api/audit", headers=A).text,
    ]
    for text in leaked:
        assert SECRET not in text
    assert preview["headers"]["Authorization"] == "***"
    assert env.c.get("/api/connection-settings/rag-prod", headers=A).json()["secret_keys"] == \
        ["api_key"]


def test_another_tenants_connection_settings_cannot_be_referenced(env):
    put_settings(env, h(env.keys.admin_a))  # acme has rag-prod; globex has nothing
    app_b = create_app(env, h(env.keys.admin_b), "conn:rag-prod#api_key")
    env.server.requests.clear()
    t = env.c.post(f"/api/applications/{app_b['id']}/test-connection", headers=h(env.keys.op_b),
                   json={"query": "x"}).json()
    assert t["ok"] is False
    cred = step(t, "credentials")
    assert cred["ok"] is False and "no connection settings named 'rag-prod'" in cred["detail"]
    assert SECRET not in json.dumps(t)
    assert all(r.headers.get("authorization") != f"Bearer {SECRET}" for r in env.server.requests)
    # once globex stores ITS OWN value under the same name, that value (not acme's) is used
    put_settings(env, h(env.keys.admin_b), secret=OTHER)
    env.server.requests.clear()
    t2 = env.c.post(f"/api/applications/{app_b['id']}/test-connection", headers=h(env.keys.op_b),
                    json={"query": "indemnity arbitration clause 0 duties of party A0 under "
                                   "schedule 0"}).json()
    assert t2["ok"] is False  # the fake service only accepts acme's key -> 401 on the query
    auth = {r.headers.get("authorization") for r in env.server.requests if "query" in r.path}
    assert auth == {f"Bearer {OTHER}"}
    assert OTHER not in json.dumps(t2)


def test_missing_secret_field_and_missing_settings_have_clear_value_free_errors(env):
    A = h(env.keys.admin_a)
    put_settings(env, A, field="other_field")
    app = create_app(env, A, "conn:rag-prod#api_key")
    t = env.c.post(f"/api/applications/{app['id']}/test-connection", headers=A, json={}).json()
    detail = step(t, "credentials")["detail"]
    assert "no secret field 'api_key'" in detail and SECRET not in detail


def test_env_references_still_work(env):
    A = h(env.keys.admin_a)
    app = create_app(env, A, "env:TEST_RAG_KEY")
    t = env.c.post(f"/api/applications/{app['id']}/test-connection", headers=A, json={}).json()
    assert t["ok"] is True, t


def test_platform_own_environment_variables_cannot_be_exfiltrated_by_a_connector(env):
    A = h(env.keys.admin_a)
    app = create_app(env, A, "env:RAGOPTIMA_ENCRYPTION_KEYS")
    env.server.requests.clear()
    t = env.c.post(f"/api/applications/{app['id']}/test-connection", headers=A, json={}).json()
    assert t["ok"] is False and "may not be referenced" in step(t, "credentials")["detail"]
    assert "platform-master-key" not in json.dumps(t)
    assert all("platform-master-key" not in str(r.headers) for r in env.server.requests)


def test_env_allowlist_restricts_which_variables_connectors_may_name(tmp_path):
    server = start_server()
    ov = AppOverrides(secrets=EnvSecretResolver({"TEST_RAG_KEY": SECRET, "OTHER_KEY": SECRET}))
    try:
        with running_stack(tmp_path, overrides=ov,
                           platform={"connector_env_allowlist": ["TEST_*"]}) as st:
            env = SimpleNamespace(**vars(st), server=server)
            A = h(env.keys.admin_a)
            ok = create_app(env, A, "env:TEST_RAG_KEY")
            no = create_app(env, A, "env:OTHER_KEY")
            assert env.c.post(f"/api/applications/{ok['id']}/test-connection", headers=A,
                              json={}).json()["ok"] is True
            t = env.c.post(f"/api/applications/{no['id']}/test-connection", headers=A,
                           json={}).json()
            assert t["ok"] is False and "may not be referenced" in step(t, "credentials")["detail"]
    finally:
        server.stop()


def test_conn_reference_without_an_encryption_key_explains_what_is_missing(tmp_path):
    server = start_server()
    try:
        with running_stack(tmp_path, platform={"encryption_keys": None}) as st:
            env = SimpleNamespace(**vars(st), server=server)
            A = h(env.keys.admin_a)
            app = create_app(env, A, "conn:rag-prod#api_key")
            t = env.c.post(f"/api/applications/{app['id']}/test-connection", headers=A,
                           json={}).json()
            assert t["ok"] is False
            assert "RAGOPTIMA_ENCRYPTION_KEYS is not set" in step(t, "credentials")["detail"]
    finally:
        server.stop()


# ------------------------------------------------------------------------------- unit level
class FakeSource:
    def __init__(self, data):
        self.data, self.asked = data, []

    def reveal(self, tenant_id, name):
        self.asked.append((tenant_id, name))
        try:
            return self.data[(tenant_id, name)]
        except KeyError:
            raise LookupError(name) from None


def test_resolver_only_asks_for_its_own_tenant():
    src = FakeSource({("acme", "p"): {"k": "acme-secret"}, ("globex", "p"): {"k": "globex-secret"}})
    r = TenantSecretResolver("acme", connections=src)
    assert r.resolve("conn:p#k") == "acme-secret"
    assert src.asked == [("acme", "p")]
    with pytest.raises(SecretNotFoundError):
        TenantSecretResolver("initech", connections=src).resolve("conn:p#k")


@pytest.mark.parametrize("ref", ["conn:p", "conn:#k", "conn:p#", "conn:p#k#z", "conn:a/b#k",
                                 "vault:p", "sk-plain-value", "env:", "conn:p#k "])
def test_malformed_or_unsupported_references_are_rejected(ref):
    r = TenantSecretResolver("acme", connections=FakeSource({}))
    with pytest.raises(SecretNotFoundError):
        r.resolve(ref)
    with pytest.raises(ValueError):
        AuthConfig(type="bearer", secret_ref=ref)


def test_decryption_failures_do_not_echo_anything_sensitive():
    class Broken:
        def reveal(self, tenant_id, name):
            raise RuntimeError("fernet blew up with token gAAAA-secret-material")

    with pytest.raises(SecretNotFoundError) as e:
        TenantSecretResolver("acme", connections=Broken()).resolve("conn:p#k")
    assert "gAAAA" not in str(e.value) and "RuntimeError" in str(e.value)


def test_conn_reference_is_valid_in_a_connector_definition():
    cfg = AuthConfig(type="bearer", secret_ref="conn:rag-prod#api_key")
    assert cfg.secret_ref == "conn:rag-prod#api_key"
