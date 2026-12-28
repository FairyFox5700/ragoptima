"""Authentication, roles and API keys.

Foundations, not a full IAM product:

* **Roles -> permissions** (static, least privilege): ``viewer`` read; ``operator`` read + run
  experiments; ``approver`` additionally approve/export configurations; ``admin`` additionally
  manage keys, connection settings, audit and retention within its own tenant.
* **API keys**: ``rgo_<8-char id>_<secret>``; only an HMAC-SHA256 (server secret) is stored.
  Keys belong to exactly one tenant - the tenant is *never* taken from a client header.
* **Bootstrap/legacy key**: ``RAGOPTIMA_BOOTSTRAP_ADMIN_KEY`` (or the old ``--api-key``) maps to
  a platform admin of the ``default`` tenant (the only principal allowed to mint keys for other
  tenants and to see across tenants).
* ``auth_mode=disabled`` (the local default) yields an anonymous platform-admin principal so the
  milestone-1 workflow keeps working. **Do not expose that mode to a network.**
* Seam: :class:`Authenticator` is the single place to add OIDC/JWT validation later.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import select, update

from ragoptima.clock import Clock, aware, utcnow
from ragoptima.persistence.db import Database
from ragoptima.persistence.platform_models import DEFAULT_TENANT, ApiKeyRow
from ragoptima.settings import PlatformSettings


class Role(StrEnum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    APPROVER = "approver"
    ADMIN = "admin"


class Permission(StrEnum):
    READ = "read"
    RUN = "run"
    APPROVE = "approve"
    MANAGE = "manage"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset({Permission.READ}),
    Role.OPERATOR: frozenset({Permission.READ, Permission.RUN}),
    Role.APPROVER: frozenset({Permission.READ, Permission.RUN, Permission.APPROVE}),
    Role.ADMIN: frozenset(Permission),
}


@dataclass(frozen=True)
class Principal:
    id: str
    tenant_id: str
    role: Role
    method: str  # anonymous | bootstrap | api_key
    platform_admin: bool = False
    key_id: str | None = None

    def can(self, perm: Permission) -> bool:
        return perm in ROLE_PERMISSIONS[self.role]


class AuthError(Exception):
    def __init__(self, status: int, code: str, message: str,
                 headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}


ANONYMOUS = Principal("anonymous", DEFAULT_TENANT, Role.ADMIN, "anonymous", platform_admin=True)


def _public(r: ApiKeyRow) -> dict[str, Any]:
    def iso(d: datetime | None) -> str | None:
        d = aware(d)
        return d.isoformat() if d else None

    return {"id": r.id, "tenant_id": r.tenant_id, "name": r.name, "role": r.role,
            "key_prefix": r.key_prefix, "created_by": r.created_by,
            "created_at": iso(r.created_at), "expires_at": iso(r.expires_at),
            "revoked_at": iso(r.revoked_at), "last_used_at": iso(r.last_used_at)}


class ApiKeyStore:
    LAST_USED_GRANULARITY = timedelta(minutes=1)

    def __init__(self, db: Database, hash_secret: str, clock: Clock = utcnow) -> None:
        self.db = db
        self._secret = hash_secret.encode()
        self.clock = clock

    def _hash(self, plaintext: str) -> str:
        return hmac.new(self._secret, plaintext.encode(), hashlib.sha256).hexdigest()

    def create(self, tenant_id: str, name: str, role: Role, created_by: str = "",
               ttl_days: int | None = None) -> tuple[dict[str, Any], str]:
        prefix = secrets.token_hex(4)
        plaintext = f"rgo_{prefix}_{secrets.token_urlsafe(32)}"
        now = self.clock()
        with self.db.session() as ses:
            row = ApiKeyRow(tenant_id=tenant_id, name=name, role=role.value, key_prefix=prefix,
                            key_hash=self._hash(plaintext), created_by=created_by, created_at=now,
                            expires_at=now + timedelta(days=ttl_days) if ttl_days else None)
            ses.add(row)
            ses.flush()
            return _public(row), plaintext

    def authenticate(self, plaintext: str) -> Principal | None:
        h = self._hash(plaintext)
        now = self.clock()
        with self.db.session() as ses:
            row = ses.scalar(select(ApiKeyRow).where(ApiKeyRow.key_hash == h))
            if row is None or row.revoked_at is not None:
                return None
            exp = aware(row.expires_at)
            if exp is not None and exp <= now:
                return None
            last = aware(row.last_used_at)
            if last is None or now - last > self.LAST_USED_GRANULARITY:
                ses.execute(update(ApiKeyRow).where(ApiKeyRow.id == row.id).values(last_used_at=now))
            return Principal(id=f"key:{row.id}", tenant_id=row.tenant_id, role=Role(row.role),
                             method="api_key", key_id=row.id)

    def revoke(self, key_id: str, tenant_id: str | None) -> dict[str, Any] | None:
        with self.db.session() as ses:
            row = ses.get(ApiKeyRow, key_id)
            if row is None or (tenant_id is not None and row.tenant_id != tenant_id):
                return None
            if row.revoked_at is None:
                row.revoked_at = self.clock()
            return _public(row)

    def list_keys(self, tenant_id: str | None) -> list[dict[str, Any]]:
        q = select(ApiKeyRow).order_by(ApiKeyRow.created_at)
        if tenant_id is not None:
            q = q.where(ApiKeyRow.tenant_id == tenant_id)
        with self.db.session() as ses:
            return [_public(r) for r in ses.scalars(q).all()]


def extract_credential(headers: Mapping[str, str]) -> str | None:
    key = headers.get("x-api-key")
    if key:
        return key.strip()
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


class Authenticator:
    def __init__(self, settings: PlatformSettings, keys: ApiKeyStore,
                 legacy_api_key: str | None = None) -> None:
        self.keys = keys
        self.mode = "api_key" if (legacy_api_key or settings.auth_mode == "api_key") else "disabled"
        b = settings.bootstrap_admin_key.get_secret_value() if settings.bootstrap_admin_key else None
        self._bootstrap = [k for k in (b, legacy_api_key) if k]

    @property
    def enabled(self) -> bool:
        return self.mode == "api_key"

    def authenticate(self, headers: Mapping[str, str]) -> Principal:
        if not self.enabled:
            return ANONYMOUS
        cred = extract_credential(headers)
        if not cred:
            raise AuthError(401, "unauthorized", "missing credentials (X-API-Key or Bearer token)")
        for b in self._bootstrap:
            if hmac.compare_digest(cred.encode(), b.encode()):
                return Principal("bootstrap-admin", DEFAULT_TENANT, Role.ADMIN, "bootstrap",
                                 platform_admin=True)
        p = self.keys.authenticate(cred)
        if p is None:
            raise AuthError(401, "unauthorized", "invalid, expired or revoked API key")
        return p
