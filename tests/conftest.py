from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.support.http_server import LocalServer


@pytest.fixture
def local_server() -> Iterator[LocalServer]:
    srv = LocalServer().start()
    try:
        yield srv
    finally:
        srv.stop()
