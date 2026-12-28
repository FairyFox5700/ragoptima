"""Secret references. Connector definitions never contain secret values - only references.

Supported reference schemes (resolved just-in-time, never persisted, logged or returned):

* ``env:NAME`` - the server's environment variable ``NAME``.
* ``conn:NAME#KEY`` - secret field ``KEY`` of the caller's *own tenant's* encrypted connection
  settings ``NAME`` (``PUT /api/connection-settings/NAME``). Another tenant's settings can never
  be referenced: the resolver is bound to the tenant that owns the application.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

ENV_REF_PATTERN = re.compile(r"^env:[A-Za-z_][A-Za-z0-9_]{0,127}$")
CONN_REF_PATTERN = re.compile(r"^conn:[A-Za-z0-9_.-]{1,128}#[A-Za-z0-9_.-]{1,128}$")
SECRET_REF_PATTERN = re.compile(
    r"^(?:env:[A-Za-z_][A-Za-z0-9_]{0,127}|conn:[A-Za-z0-9_.-]{1,128}#[A-Za-z0-9_.-]{1,128})$")
# The platform's own secrets must never be readable through a tenant-defined connector.
RESERVED_ENV_PREFIXES = ("RAGOPTIMA_",)


class SecretNotFoundError(LookupError):
    """The referenced secret does not exist (the message never contains secret material)."""


class SecretResolver(Protocol):
    def resolve(self, ref: str) -> str: ...


class EnvSecretResolver:
    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ if environ is not None else os.environ

    def resolve(self, ref: str) -> str:
        if not ENV_REF_PATTERN.match(ref):
            raise SecretNotFoundError(f"unsupported secret reference {ref!r}; use env:NAME")
        value = self._environ.get(ref[4:])
        if not value:
            raise SecretNotFoundError(f"secret {ref!r} is not set in the server environment")
        return value


class ConnectionSecretSource(Protocol):
    """What the encrypted store offers a resolver: one tenant's decrypted secret fields."""

    def reveal(self, tenant_id: str, name: str) -> dict[str, Any]: ...


class TenantSecretResolver:
    """Resolver for one tenant's connectors: ``env:NAME`` (allow-listed, never the platform's own
    variables) and ``conn:NAME#KEY`` (the tenant's own encrypted connection settings).

    Error messages name the reference, never a value, and never say whether a *different*
    tenant has settings of that name.
    """

    def __init__(self, tenant_id: str, *, env: SecretResolver | None = None,
                 connections: ConnectionSecretSource | None = None,
                 env_allowlist: Sequence[str] | None = None) -> None:
        self.tenant_id = tenant_id
        self._env = env or EnvSecretResolver()
        self._connections = connections
        self._allow = tuple(env_allowlist) if env_allowlist else None

    def _env_allowed(self, name: str) -> bool:
        if self._allow is not None:
            return any(name == a or (a.endswith("*") and name.startswith(a[:-1]))
                       for a in self._allow)
        return not name.startswith(RESERVED_ENV_PREFIXES)

    def resolve(self, ref: str) -> str:
        if ENV_REF_PATTERN.match(ref):
            name = ref[4:]
            if not self._env_allowed(name):
                raise SecretNotFoundError(
                    f"secret {ref!r} may not be referenced by a connector on this server")
            return self._env.resolve(ref)
        if CONN_REF_PATTERN.match(ref):
            return self._resolve_connection(ref)
        raise SecretNotFoundError(
            f"unsupported secret reference {ref!r}; use env:NAME or conn:NAME#KEY")

    def _resolve_connection(self, ref: str) -> str:
        name, _, key = ref[5:].partition("#")
        if self._connections is None:
            raise SecretNotFoundError(
                f"secret {ref!r} cannot be resolved: encrypted connection settings are not "
                "available on this server (RAGOPTIMA_ENCRYPTION_KEYS is not set)")
        try:
            fields = self._connections.reveal(self.tenant_id, name)
        except LookupError:
            raise SecretNotFoundError(f"secret {ref!r}: no connection settings named "
                                      f"{name!r} for this tenant") from None
        except Exception as e:  # noqa: BLE001 - decryption/key problems: say nothing sensitive
            raise SecretNotFoundError(
                f"secret {ref!r} could not be decrypted ({type(e).__name__})") from None
        value = fields.get(key)
        if not isinstance(value, str) or not value:
            raise SecretNotFoundError(
                f"secret {ref!r}: connection settings {name!r} have no secret field {key!r}")
        return value


def scrub(text: str, secrets: list[str]) -> str:
    """Remove every known secret value from ``text`` (defence in depth for error messages)."""
    for s in secrets:
        if s and len(s) >= 4:
            text = text.replace(s, "***")
    return text
