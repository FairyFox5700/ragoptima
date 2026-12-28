"""Phase 9 security foundations: roles, API keys, tenant guard, rate limiting, secrets
encryption + rotation, audit hash chain, PII redaction, retention."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update

from ragoptima.persistence.db import Database
from ragoptima.persistence.models import EvaluationRow, StudyRow, TrialCaseRow, TrialRow
from ragoptima.persistence.platform_models import (
    AuditEventRow,
    ConnectionSettingRow,
    JobRow,
    ResourceOwnerRow,
)
from ragoptima.security.audit import AuditLog
from ragoptima.security.auth import (
    ANONYMOUS,
    ApiKeyStore,
    Authenticator,
    AuthError,
    Permission,
    Role,
)
from ragoptima.security.pii import (
    RegexRedactor,
    RetentionPolicy,
    apply_retention,
    scrub_payload,
)
from ragoptima.security.ratelimit import RedisFixedWindowLimiter, TokenBucketLimiter
from ragoptima.security.rbac import is_public, required_permission
from ragoptima.security.secrets import (
    ConnectionNotFound,
    ConnectionSettingsStore,
    SecretBox,
    SecretsError,
)
from ragoptima.security.tenancy import TenantGuard
from ragoptima.settings import PlatformSettings
from tests.fakes import FakeClock


@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{(tmp_path / 's.db').as_posix()}")
    d.create_all()
    return d


# ------------------------------------------------------------------ RBAC policy
@pytest.mark.parametrize("method,path,perm", [
    ("GET", "/api/jobs", Permission.READ),
    ("GET", "/api/optimization/abc/trials", Permission.READ),
    ("POST", "/api/jobs/optimization", Permission.RUN),
    ("POST", "/api/jobs/x/cancel", Permission.RUN),
    ("POST", "/api/optimization/start", Permission.RUN),
    ("POST", "/api/optimization/abc/export", Permission.APPROVE),
    ("GET", "/api/audit/events", Permission.MANAGE),
    ("POST", "/api/admin/api-keys", Permission.MANAGE),
    ("GET", "/api/connection-settings/x", Permission.MANAGE),
    ("DELETE", "/api/anything/new", Permission.RUN),      # unknown mutations default to run
    ("POST", "/api/datasets/import", Permission.RUN),
])
def test_route_permission_policy(method, path, perm):
    assert required_permission(method, path) == perm


def test_public_paths_are_only_health_and_docs():
    assert all(is_public(p) for p in ("/health", "/health/ready", "/docs", "/openapi.json"))
    assert not is_public("/api/jobs") and not is_public("/healthz-secret")


def test_roles_form_a_strict_ladder_of_permissions():
    from ragoptima.security.auth import Principal

    def p(role):
        return Principal("x", "t", role, "api_key")

    assert p(Role.VIEWER).can(Permission.READ) and not p(Role.VIEWER).can(Permission.RUN)
    assert p(Role.OPERATOR).can(Permission.RUN) and not p(Role.OPERATOR).can(Permission.APPROVE)
    assert p(Role.APPROVER).can(Permission.APPROVE) and not p(Role.APPROVER).can(Permission.MANAGE)
    assert all(p(Role.ADMIN).can(x) for x in Permission)


# ------------------------------------------------------------------ authentication / keys
def make_auth(db, **kw):
    s = PlatformSettings(auth_mode="api_key", key_hash_secret="pepper", **kw)
    keys = ApiKeyStore(db, "pepper")
    return Authenticator(s, keys), keys


def test_auth_disabled_yields_anonymous_platform_admin(db):
    a = Authenticator(PlatformSettings(), ApiKeyStore(db, "p"))
    assert not a.enabled and a.authenticate({}) is ANONYMOUS and ANONYMOUS.platform_admin


def test_missing_and_invalid_credentials_are_401(db):
    a, _ = make_auth(db)
    for headers in ({}, {"x-api-key": "nope"}, {"authorization": "Bearer nope"}):
        with pytest.raises(AuthError) as e:
            a.authenticate(headers)
        assert e.value.status == 401


def test_api_key_roundtrip_is_hashed_at_rest_and_bound_to_tenant_and_role(db):
    a, keys = make_auth(db)
    rec, plaintext = keys.create("acme", "ci", Role.OPERATOR, created_by="admin")
    p = a.authenticate({"x-api-key": plaintext})
    assert (p.tenant_id, p.role, p.method, p.platform_admin) == ("acme", Role.OPERATOR, "api_key", False)
    assert a.authenticate({"authorization": f"Bearer {plaintext}"}).tenant_id == "acme"
    with db.session() as ses:
        dump = json.dumps([r[0] for r in ses.execute(text("SELECT key_hash FROM api_keys"))])
    assert plaintext not in dump and plaintext.split("_")[2] not in dump
    assert rec["key_prefix"] in plaintext


def test_revoked_and_expired_keys_are_rejected(db):
    clock = FakeClock()
    keys = ApiKeyStore(db, "pepper", clock=clock)
    a = Authenticator(PlatformSettings(auth_mode="api_key"), keys)
    rec, k1 = keys.create("t", "a", Role.VIEWER)
    _, k2 = keys.create("t", "b", Role.VIEWER, ttl_days=1)
    assert a.authenticate({"x-api-key": k1}) and a.authenticate({"x-api-key": k2})
    keys.revoke(rec["id"], "t")
    with pytest.raises(AuthError):
        a.authenticate({"x-api-key": k1})
    clock.advance(2 * 86400)
    with pytest.raises(AuthError):
        a.authenticate({"x-api-key": k2})


def test_key_hash_depends_on_server_secret(db):
    keys = ApiKeyStore(db, "secret-1")
    _, plaintext = keys.create("t", "a", Role.VIEWER)
    assert ApiKeyStore(db, "secret-2").authenticate(plaintext) is None


def test_bootstrap_and_legacy_keys_are_default_tenant_platform_admins(db):
    s = PlatformSettings(auth_mode="api_key", bootstrap_admin_key="boot")
    a = Authenticator(s, ApiKeyStore(db, "p"), legacy_api_key="legacy")
    for k in ("boot", "legacy"):
        p = a.authenticate({"x-api-key": k})
        assert p.platform_admin and p.tenant_id == "default" and p.role == Role.ADMIN
    assert Authenticator(PlatformSettings(), ApiKeyStore(db, "p"), "legacy").enabled


def test_keys_cannot_be_revoked_across_tenants(db):
    keys = ApiKeyStore(db, "p")
    rec, _ = keys.create("a", "k", Role.VIEWER)
    assert keys.revoke(rec["id"], "b") is None
    assert keys.revoke(rec["id"], "a")["revoked_at"]


# ------------------------------------------------------------------ tenant isolation
def test_tenant_guard_hides_other_tenants_resources_with_404(db):
    from ragoptima.security.auth import Principal

    g = TenantGuard(db)
    with db.session() as ses:
        ses.add(JobRow(id="job1", tenant_id="acme", idempotency_key="k", spec_json={}))
    g.assign("study", "s-acme", "acme")
    me = Principal("u", "acme", Role.ADMIN, "api_key")
    other = Principal("v", "evil", Role.ADMIN, "api_key")
    g.check_path_params(me, {"job_id": "job1", "study_id": "s-acme"})
    for params in ({"job_id": "job1"}, {"study_id": "s-acme"}):
        with pytest.raises(AuthError) as e:
            g.check_path_params(other, params)
        assert e.value.status == 404
    with pytest.raises(AuthError):
        g.check_path_params(other, {}, {"study_id": "s-acme"})
    g.check_path_params(ANONYMOUS, {"study_id": "s-acme"})        # platform admin bypass
    g.check_path_params(other, {"job_id": "unknown-job"})          # nonexistent: handler 404s


def test_unowned_legacy_studies_belong_to_default_tenant(db):
    g = TenantGuard(db)
    assert g.owner_of("study", "whatever") == "default"
    g.assign("study", "x", "acme")
    g.assign("study", "x", "other")                                 # first owner wins
    assert g.owner_of("study", "x") == "acme"
    with db.session() as ses:
        assert ses.get(ResourceOwnerRow, ("study", "x")).tenant_id == "acme"


# ------------------------------------------------------------------ rate limiting
def test_token_bucket_allows_burst_then_throttles_then_refills():
    now = [0.0]
    rl = TokenBucketLimiter(per_minute=60, burst=3, clock=lambda: now[0])
    assert [rl.check("a").allowed for _ in range(4)] == [True, True, True, False]
    d = rl.check("a")
    assert not d.allowed and 0 < d.retry_after <= 1.0
    now[0] += 2.0
    assert rl.check("a").allowed
    assert rl.check("b").allowed                                    # keys are independent


def test_token_bucket_memory_is_bounded():
    rl = TokenBucketLimiter(60, 5, max_keys=100)
    for i in range(1000):
        rl.check(f"k{i}")
    assert len(rl._buckets) <= 100


def test_redis_limiter_counts_per_window_and_fails_open_to_local(monkeypatch):
    import fakeredis

    client = fakeredis.FakeRedis()
    local = TokenBucketLimiter(1000, 1000)
    t = [1_000_000.0]
    rl = RedisFixedWindowLimiter(client, per_minute=3, fallback=local, clock=lambda: t[0])
    assert [rl.check("u").allowed for _ in range(4)] == [True, True, True, False]
    t[0] += 61
    assert rl.check("u").allowed                                    # new window

    class Broken:
        def pipeline(self):
            raise ConnectionError("redis down")

    rl2 = RedisFixedWindowLimiter(Broken(), per_minute=1, fallback=local)
    assert all(rl2.check("u").allowed for _ in range(5))            # degrades, never 500s


# ------------------------------------------------------------------ secrets
def test_secretbox_roundtrip_and_ciphertext_hides_plaintext():
    box = SecretBox([SecretBox.generate_key()])
    tok = box.encrypt({"api_key": "sk-very-secret"})
    assert "sk-very-secret" not in tok and box.decrypt(tok) == {"api_key": "sk-very-secret"}


def test_secretbox_rotation_old_tokens_still_decrypt_and_rotate():
    k1, k2 = SecretBox.generate_key(), SecretBox.generate_key()
    old = SecretBox([k1]).encrypt({"t": "x"})
    box = SecretBox([k2, k1])                                       # new primary, old still accepted
    assert box.decrypt(old) == {"t": "x"}
    rotated = box.rotate(old)
    assert SecretBox([k2]).decrypt(rotated) == {"t": "x"}           # decryptable without old key
    with pytest.raises(SecretsError):
        SecretBox([k2]).decrypt(old)


def test_secretbox_rejects_bad_keys_and_tampering():
    with pytest.raises(SecretsError):
        SecretBox(["not-a-fernet-key"])
    with pytest.raises(SecretsError):
        SecretBox([])
    box = SecretBox([SecretBox.generate_key()])
    tok = box.encrypt({"a": "b"})
    with pytest.raises(SecretsError):
        box.decrypt(tok[:-4] + "AAAA")
    assert SecretBox.from_setting(None) is None and SecretBox.from_setting(" , ") is None


def test_connection_settings_store_encrypts_at_rest_and_never_lists_secrets(db):
    box = SecretBox([SecretBox.generate_key()])
    st = ConnectionSettingsStore(db, box)
    out = st.put("acme", "prod-rag", "http", {"url": "https://rag.example"},
                 {"api_key": "sk-top-secret", "password": "hunter2"})
    assert out["secret_keys"] == ["api_key", "password"] and "sk-top-secret" not in json.dumps(out)
    with db.session() as ses:
        row = ses.scalar(select(ConnectionSettingRow))
        assert "sk-top-secret" not in row.secrets_enc and "hunter2" not in row.secrets_enc
        assert row.config_json == {"url": "https://rag.example"}
    assert "sk-top-secret" not in json.dumps(st.get("acme", "prod-rag"))
    assert "sk-top-secret" not in json.dumps(st.list_all("acme"))
    assert st.reveal("acme", "prod-rag")["api_key"] == "sk-top-secret"
    assert st.list_all("other") == []
    with pytest.raises(ConnectionNotFound):
        st.reveal("other", "prod-rag")                              # tenant scoped
    st.delete("acme", "prod-rag")
    with pytest.raises(ConnectionNotFound):
        st.get("acme", "prod-rag")


def test_connection_settings_refuse_secrets_without_a_key_and_support_rotation(db):
    with pytest.raises(SecretsError, match="ENCRYPTION_KEYS"):
        ConnectionSettingsStore(db, None).put("t", "n", "k", {}, {"a": "b"})
    ConnectionSettingsStore(db, None).put("t", "plain", "k", {"x": 1}, {})   # no secrets: fine
    k1, k2 = SecretBox.generate_key(), SecretBox.generate_key()
    ConnectionSettingsStore(db, SecretBox([k1])).put("t", "n", "k", {}, {"a": "b"})
    assert ConnectionSettingsStore(db, SecretBox([k2, k1])).rotate_all() == 1
    assert ConnectionSettingsStore(db, SecretBox([k2])).reveal("t", "n") == {"a": "b"}


# ------------------------------------------------------------------ audit
def test_audit_chain_verifies_and_detects_tampering_and_deletion(db):
    clock = FakeClock()
    log = AuditLog(db, clock=clock)
    for i in range(5):
        clock.advance(1)
        log.record(tenant_id="acme", actor="u", action=f"a{i}", details={"i": i})
    log.record(tenant_id="other", actor="u", action="x")
    assert log.verify("acme").ok and log.verify("acme").checked == 5 and log.verify("other").ok
    # tamper: rewrite a middle event through SQL (ORM refuses)
    with db.session() as ses:
        ses.execute(update(AuditEventRow).where(
            AuditEventRow.tenant_id == "acme", AuditEventRow.seq == 3).values(actor="mallory"))
    bad = log.verify("acme")
    assert not bad.ok and bad.first_bad_seq == 3
    assert log.verify("other").ok                                   # chains are per tenant


def test_audit_detects_removed_row_in_the_middle(db):
    log = AuditLog(db)
    for i in range(4):
        log.record(tenant_id="t", actor="u", action=f"a{i}")
    with db.session() as ses:
        ses.execute(text("DELETE FROM audit_events WHERE seq = 2"))
    res = log.verify("t")
    assert not res.ok and res.first_bad_seq == 3


def test_audit_rows_are_append_only_through_the_orm(db):
    log = AuditLog(db)
    log.record(tenant_id="t", actor="u", action="a")
    with pytest.raises(RuntimeError, match="append-only"):
        with db.session() as ses:
            ses.scalar(select(AuditEventRow)).actor = "x"
    with pytest.raises(RuntimeError, match="append-only"):
        with db.session() as ses:
            ses.delete(ses.scalar(select(AuditEventRow)))


def test_audit_redacts_pii_and_secrets_in_details(db):
    log = AuditLog(db)
    ev = log.record(tenant_id="t", actor="u", action="a", details={
        "note": "contact jane.doe@example.com or 555-123-4567", "api_key": "sk-abcdef0123456789xyz",
        "nested": {"password": "hunter2"}})
    blob = json.dumps(ev["details"])
    assert "jane.doe" not in blob and "hunter2" not in blob and "sk-abcdef" not in blob
    assert "[EMAIL]" in blob


def test_audit_filtering_and_safe_record_never_raises(db, caplog):
    log = AuditLog(db)
    log.record(tenant_id="t", actor="alice", action="job.submit", resource_id="j1")
    log.record(tenant_id="t", actor="bob", action="job.cancel", resource_id="j1")
    assert log.list_events("t", actor="bob")[0] == 1
    assert log.list_events("t", resource_id="j1")[0] == 2
    assert log.list_events("nobody")[0] == 0
    log.safe_record(tenant_id=None, actor=None, action=None)         # violates NOT NULL
    assert "AUDIT WRITE FAILED" in caplog.text


# ------------------------------------------------------------------ PII
def test_regex_redactor_masks_common_pii_and_keeps_normal_text():
    r = RegexRedactor()
    s = r.redact_text("mail a.b@corp.io, ssn 123-45-6789, card 4111 1111 1111 1111, "
                      "phone +1 415-555-2671, ip 10.1.2.3, order 1234567890123 is fine")
    for tag in ("[EMAIL]", "[SSN]", "[CARD]", "[PHONE]", "[IP]"):
        assert tag in s, s
    assert "a.b@corp.io" not in s and "4111" not in s
    assert "order 1234567890123 is fine" in s                       # fails Luhn: untouched
    assert r.redact({"Authorization": "Bearer abcdefghijklmnop", "x": [1, "ok"]}) == {
        "Authorization": "[REDACTED]", "x": [1, "ok"]}
    # lists of field *names* are metadata, not secrets
    assert r.redact({"secret_field_names": ["api_key"], "password": "p"}) == {
        "secret_field_names": ["api_key"], "password": "[REDACTED]"}


def test_scrub_payload_keeps_ids_and_numbers_drops_text():
    out = scrub_payload({"case_id": "c1", "question": "Who is John?", "metrics": {"f1": 0.5},
                         "contexts": ["secret text"], "ok": True})
    assert out["case_id"] == "c1" and out["metrics"]["f1"] == 0.5 and out["ok"] is True
    assert out["question"] == "[scrubbed]" and out["contexts"] == ["[scrubbed]"]
    assert out["_retention_scrubbed"] is True


# ------------------------------------------------------------------ retention
def seed_retention(db, clock):
    old, new = clock() - timedelta(days=100), clock() - timedelta(days=1)
    with db.session() as ses:
        for jid, fin in (("old", old), ("new", new)):
            ses.add(JobRow(id=jid, tenant_id="t", idempotency_key=jid, spec_json={},
                           status="succeeded", finished_at=fin))
        ses.add(JobRow(id="live", tenant_id="t", idempotency_key="live", spec_json={},
                       status="running"))
    AuditLog(db, clock=lambda: old).record(tenant_id="t", actor="u", action="ancient")
    AuditLog(db, clock=lambda: new).record(tenant_id="t", actor="u", action="recent")


def test_retention_dry_run_changes_nothing_and_real_run_applies_policy(db):
    clock = FakeClock()
    seed_retention(db, clock)
    pol = RetentionPolicy(job_days=30, audit_days=30)
    dry = apply_retention(db, pol, now=clock(), dry_run=True)
    assert (dry.jobs_deleted, dry.audit_rows_deleted, dry.dry_run) == (1, 1, True)
    with db.session() as ses:
        assert ses.scalar(text("SELECT count(*) FROM jobs")) == 3
    rep = apply_retention(db, pol, now=clock())
    assert (rep.jobs_deleted, rep.audit_rows_deleted) == (1, 1)
    with db.session() as ses:
        ids = sorted(ses.scalars(select(JobRow.id)))
        assert ids == ["live", "new"]                               # running jobs are never purged
    assert AuditLog(db).verify("t").ok                              # survivors still verify


def test_default_policy_keeps_everything(db):
    clock = FakeClock()
    seed_retention(db, clock)
    rep = apply_retention(db, RetentionPolicy(), now=clock())
    assert rep.jobs_deleted == rep.audit_rows_deleted == rep.case_rows_scrubbed == 0


def test_case_retention_scrubs_text_but_keeps_metrics_and_is_idempotent(db):
    from ragoptima.config.registry import default_registry
    from ragoptima.config.snapshot import ConfigSnapshot
    from ragoptima.persistence.repository import Repository

    repo = Repository(db)
    snap = ConfigSnapshot.create(default_registry(), default_registry().defaults())
    repo.save_snapshot(snap)
    sid = repo.create_study("s", "random", {}, snap.config_id, "k", True)
    old = FakeClock().t - timedelta(days=90)
    with db.session() as ses:
        ses.add(TrialRow(id="t1", study_id=sid, number=0, state="complete", config_json={},
                         metrics_json={}, violations_json=[], created_at=old))
        ses.flush()
        ses.add(TrialCaseRow(id="c1", trial_id="t1", case_id="case-1", result_json={
            "case_id": "case-1", "answer": "Ms. Jane Doe lives at 1 Main St",
            "metrics": {"recall@k": 0.75}}))
        ses.add(EvaluationRow(id="e1", kind="baseline", partition="train", study_id=sid,
                              config_id=snap.config_id, aggregate_json={}, simulated=True,
                              cases_json=[{"case_id": "case-1", "answer": "private"}],
                              created_at=old))
    rep = apply_retention(db, RetentionPolicy(case_days=30), now=FakeClock().t)
    assert (rep.case_rows_scrubbed, rep.evaluation_rows_scrubbed) == (1, 1)
    with db.session() as ses:
        payload = ses.get(TrialCaseRow, "c1").result_json
        assert payload["answer"] == "[scrubbed]" and payload["metrics"]["recall@k"] == 0.75
        assert ses.get(EvaluationRow, "e1").cases_json[0]["answer"] == "[scrubbed]"
        assert ses.get(StudyRow, sid) is not None
    again = apply_retention(db, RetentionPolicy(case_days=30), now=FakeClock().t)
    assert (again.case_rows_scrubbed, again.evaluation_rows_scrubbed) == (0, 0)
