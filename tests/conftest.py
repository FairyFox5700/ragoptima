from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ragoptima.api.app import AppOverrides, Settings, create_app
from ragoptima.connectors.secrets import EnvSecretResolver
from ragoptima.synthetic.corpus import SyntheticWorld, build_world
from tests.support.http_server import LocalServer


@pytest.fixture(scope="module")
def world() -> SyntheticWorld:
    return build_world(seed=7)


@pytest.fixture
def local_server() -> Iterator[LocalServer]:
    srv = LocalServer().start()
    try:
        yield srv
    finally:
        srv.stop()


@dataclass
class Backend:
    client: TestClient
    server: LocalServer
    secrets: dict[str, str]


def build_backend(tmp: Path, *, local_egress: bool = True, api_key: str | None = None,
                  overrides: AppOverrides | None = None, **settings: Any) -> Iterator[Backend]:
    server = LocalServer().start()
    secrets = {"TEST_RAG_KEY": "sk-test-SECRET-123456"}
    ov = overrides or AppOverrides()
    ov.secrets = ov.secrets or EnvSecretResolver(secrets)
    app = create_app(
        Settings(database_url=f"sqlite:///{(tmp / 'api.db').as_posix()}", data_dir=str(tmp),
                 world_seed=7, api_key=api_key, egress_allow_private_networks=local_egress,
                 egress_allow_insecure_http=local_egress, **settings), ov)
    try:
        with TestClient(app) as c:
            yield Backend(c, server, secrets)
    finally:
        server.stop()


@pytest.fixture(scope="module")
def backend(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Backend]:
    yield from build_backend(tmp_path_factory.mktemp("catalog-api"))


@pytest.fixture(scope="module")
def strict_backend(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Backend]:
    """Default (strict) egress policy: no private networks, https only."""
    yield from build_backend(tmp_path_factory.mktemp("strict-api"), local_egress=False)


BackendFactory = Callable[..., Iterator[Backend]]
