"""Secret references. Connector definitions never contain secret values - only references.

Supported reference scheme: ``env:NAME`` (read from the server's environment at call time).
There is intentionally no in-database secret storage in this milestone (no encryption layer is
built); a reference is resolved just-in-time and never persisted, logged or returned by the API.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Protocol

SECRET_REF_PATTERN = re.compile(r"^env:[A-Za-z_][A-Za-z0-9_]{0,127}$")


class SecretNotFoundError(LookupError):
    """The referenced secret does not exist (the message never contains secret material)."""


class SecretResolver(Protocol):
    def resolve(self, ref: str) -> str: ...


class EnvSecretResolver:
    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ if environ is not None else os.environ

    def resolve(self, ref: str) -> str:
        if not SECRET_REF_PATTERN.match(ref):
            raise SecretNotFoundError(f"unsupported secret reference {ref!r}; use env:NAME")
        value = self._environ.get(ref[4:])
        if not value:
            raise SecretNotFoundError(f"secret {ref!r} is not set in the server environment")
        return value


def scrub(text: str, secrets: list[str]) -> str:
    """Remove every known secret value from ``text`` (defence in depth for error messages)."""
    for s in secrets:
        if s and len(s) >= 4:
            text = text.replace(s, "***")
    return text
