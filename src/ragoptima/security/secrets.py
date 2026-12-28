"""Encryption of sensitive connection settings (API keys, tokens, passwords).

* :class:`SecretBox` wraps ``cryptography``'s Fernet (AES-128-CBC + HMAC-SHA256, authenticated)
  with **key rotation**: ``RAGOPTIMA_ENCRYPTION_KEYS`` is a comma-separated list, the first key
  encrypts, every key can decrypt (``MultiFernet``). ``rotate`` re-encrypts a token under the
  primary key.
* :class:`ConnectionSettingsStore` persists a connection as clear, non-sensitive ``config`` plus
  one encrypted blob of secrets, tenant-scoped. Secrets never appear in API responses, logs or
  audit details; callers that need them (a connector at run time) call :meth:`reveal`.

Generate a key with ``ragoptima secrets generate-key``. Losing every key makes stored secrets
unrecoverable - back keys up in your secret manager, not next to the database.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import select

from ragoptima.persistence.db import Database
from ragoptima.persistence.platform_models import ConnectionSettingRow


class SecretsError(RuntimeError):
    pass


class SecretBox:
    def __init__(self, keys: list[str]) -> None:
        if not keys:
            raise SecretsError("no encryption key configured (RAGOPTIMA_ENCRYPTION_KEYS)")
        try:
            self._multi = MultiFernet([Fernet(k.encode()) for k in keys])
        except (ValueError, TypeError) as e:
            raise SecretsError("invalid Fernet key (use `ragoptima secrets generate-key`)") from e

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode()

    @classmethod
    def from_setting(cls, value: str | None) -> SecretBox | None:
        keys = [k.strip() for k in (value or "").split(",") if k.strip()]
        return cls(keys) if keys else None

    def encrypt(self, value: dict[str, Any]) -> str:
        return self._multi.encrypt(json.dumps(value, sort_keys=True).encode()).decode()

    def decrypt(self, token: str) -> dict[str, Any]:
        try:
            out = json.loads(self._multi.decrypt(token.encode()))
        except InvalidToken as e:
            raise SecretsError("cannot decrypt: wrong or rotated-out key, or corrupted data") from e
        assert isinstance(out, dict)
        return out

    def rotate(self, token: str) -> str:
        try:
            return self._multi.rotate(token.encode()).decode()
        except InvalidToken as e:
            raise SecretsError("cannot rotate: no configured key can decrypt this token") from e


class ConnectionNotFound(KeyError):
    pass


def _public(r: ConnectionSettingRow, secret_keys: list[str]) -> dict[str, Any]:
    return {"id": r.id, "tenant_id": r.tenant_id, "name": r.name, "kind": r.kind,
            "config": r.config_json, "secret_keys": secret_keys,
            "created_at": _iso(r.created_at), "updated_at": _iso(r.updated_at)}


def _iso(d: datetime) -> str:
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).isoformat()


class ConnectionSettingsStore:
    def __init__(self, db: Database, box: SecretBox | None) -> None:
        self.db = db
        self.box = box

    def _require_box(self) -> SecretBox:
        if self.box is None:
            raise SecretsError("secrets cannot be stored: RAGOPTIMA_ENCRYPTION_KEYS is not set")
        return self.box

    def put(self, tenant_id: str, name: str, kind: str, config: dict[str, Any],
            secrets: dict[str, Any]) -> dict[str, Any]:
        enc = self._require_box().encrypt(secrets) if secrets else ""
        now = datetime.now(UTC)
        with self.db.session() as ses:
            row = ses.scalar(select(ConnectionSettingRow).where(
                ConnectionSettingRow.tenant_id == tenant_id, ConnectionSettingRow.name == name))
            if row is None:
                row = ConnectionSettingRow(tenant_id=tenant_id, name=name, kind=kind,
                                           config_json=config, secrets_enc=enc,
                                           created_at=now, updated_at=now)
                ses.add(row)
            else:
                row.kind, row.config_json, row.secrets_enc, row.updated_at = kind, config, enc, now
            ses.flush()
            return _public(row, sorted(secrets))

    def _row(self, ses: Any, tenant_id: str, name: str) -> ConnectionSettingRow:
        row = ses.scalar(select(ConnectionSettingRow).where(
            ConnectionSettingRow.tenant_id == tenant_id, ConnectionSettingRow.name == name))
        if row is None:
            raise ConnectionNotFound(name)
        return row  # type: ignore[no-any-return]

    def get(self, tenant_id: str, name: str) -> dict[str, Any]:
        with self.db.session() as ses:
            row = self._row(ses, tenant_id, name)
            keys = sorted(self._require_box().decrypt(row.secrets_enc)) if row.secrets_enc else []
            return _public(row, keys)

    def reveal(self, tenant_id: str, name: str) -> dict[str, Any]:
        """Decrypted secrets - for connectors at run time only; never expose via the API."""
        with self.db.session() as ses:
            row = self._row(ses, tenant_id, name)
            return self._require_box().decrypt(row.secrets_enc) if row.secrets_enc else {}

    def list_all(self, tenant_id: str) -> list[dict[str, Any]]:
        with self.db.session() as ses:
            rows = ses.scalars(select(ConnectionSettingRow).where(
                ConnectionSettingRow.tenant_id == tenant_id).order_by(
                ConnectionSettingRow.name)).all()
            return [_public(r, sorted(self._require_box().decrypt(r.secrets_enc))
                            if r.secrets_enc else []) for r in rows]

    def delete(self, tenant_id: str, name: str) -> None:
        with self.db.session() as ses:
            ses.delete(self._row(ses, tenant_id, name))

    def rotate_all(self) -> int:
        """Re-encrypt every stored secret under the primary key. Returns rows rewritten."""
        box = self._require_box()
        n = 0
        with self.db.session() as ses:
            for row in ses.scalars(select(ConnectionSettingRow)).all():
                if row.secrets_enc:
                    row.secrets_enc = box.rotate(row.secrets_enc)
                    n += 1
        return n
