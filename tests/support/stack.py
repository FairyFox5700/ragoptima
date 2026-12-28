"""A full app (auth on, inline job backend, local egress allowed) with two tenants' API keys."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from ragoptima.api.app import AppOverrides, Settings, create_app
from ragoptima.settings import PlatformSettings


def h(key: str) -> dict[str, str]:
    return {"X-API-Key": key}


@contextmanager
def running_stack(tmp: Path, *, platform: dict[str, Any] | None = None,
                  overrides: AppOverrides | None = None, local_egress: bool = True,
                  **settings: Any) -> Iterator[SimpleNamespace]:
    pkw: dict[str, Any] = dict(
        auth_mode="api_key", bootstrap_admin_key="boot-key", key_hash_secret="pepper",
        encryption_keys=Fernet.generate_key().decode(), rate_limit_per_minute=1_000_000,
        rate_limit_burst=1_000_000, execution_backend="inline", job_retry_backoff_seconds=0)
    pkw.update(platform or {})
    ps = PlatformSettings(**pkw)
    app = create_app(
        Settings(database_url=f"sqlite:///{(tmp / 'stack.db').as_posix()}", data_dir=str(tmp),
                 world_seed=7, platform=ps, egress_allow_private_networks=local_egress,
                 egress_allow_insecure_http=local_egress, **settings), overrides or AppOverrides())
    with TestClient(app) as c:
        def mint(role: str, tenant: str) -> str:
            r = c.post("/api/admin/api-keys", headers=h("boot-key"),
                       json={"name": f"{role}-{tenant}", "role": role, "tenant_id": tenant})
            assert r.status_code == 201, r.text
            return str(r.json()["api_key"])

        keys = SimpleNamespace(
            admin_a=mint("admin", "acme"), op_a=mint("operator", "acme"),
            viewer_a=mint("viewer", "acme"), admin_b=mint("admin", "globex"),
            op_b=mint("operator", "globex"), boot="boot-key")
        yield SimpleNamespace(c=c, app=app, keys=keys, mint=mint)
