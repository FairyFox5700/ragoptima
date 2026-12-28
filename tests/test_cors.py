"""CORS: off by default, explicit origins only, never a wildcard."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ragoptima.settings import PlatformSettings
from tests.support.stack import h, running_stack

ORIGIN = "https://studio.example.com"
EVIL = "https://evil.example.net"
PREFLIGHT = {"Access-Control-Request-Method": "POST",
             "Access-Control-Request-Headers": "x-api-key,content-type,idempotency-key"}


def test_cors_is_off_by_default(tmp_path):
    assert PlatformSettings().cors_allowed_origins == []
    with running_stack(tmp_path) as st:
        r = st.c.get("/health/live", headers={"Origin": ORIGIN})
        assert r.status_code == 200 and "access-control-allow-origin" not in r.headers
        pre = st.c.options("/api/jobs/optimization", headers={"Origin": ORIGIN, **PREFLIGHT})
        assert "access-control-allow-origin" not in pre.headers
        assert pre.status_code != 200 or not pre.headers.get("access-control-allow-methods")


def test_explicit_origin_gets_preflight_and_response_headers(tmp_path):
    with running_stack(tmp_path, platform={"cors_allowed_origins": [ORIGIN]}) as st:
        pre = st.c.options("/api/jobs/optimization", headers={"Origin": ORIGIN, **PREFLIGHT})
        assert pre.status_code == 200  # preflight needs no credentials
        assert pre.headers["access-control-allow-origin"] == ORIGIN
        allowed = pre.headers["access-control-allow-headers"].lower()
        assert "x-api-key" in allowed and "idempotency-key" in allowed
        assert "*" not in pre.headers["access-control-allow-origin"]
        assert "access-control-allow-credentials" not in pre.headers
        r = st.c.get("/api/optimization", headers={**h(st.keys.viewer_a), "Origin": ORIGIN})
        assert r.status_code == 200 and r.headers["access-control-allow-origin"] == ORIGIN
        assert "x-request-id" in r.headers["access-control-expose-headers"].lower()
        denied = st.c.get("/api/optimization", headers={"Origin": ORIGIN})  # no key: browser can
        assert denied.status_code == 401                                   # still read the error
        assert denied.headers["access-control-allow-origin"] == ORIGIN


def test_other_origins_are_not_allowed(tmp_path):
    with running_stack(tmp_path, platform={"cors_allowed_origins": [ORIGIN]}) as st:
        r = st.c.get("/health/live", headers={"Origin": EVIL})
        assert "access-control-allow-origin" not in r.headers
        pre = st.c.options("/api/jobs/optimization", headers={"Origin": EVIL, **PREFLIGHT})
        assert pre.status_code == 400 and "access-control-allow-origin" not in pre.headers


def test_credentials_only_when_explicitly_enabled(tmp_path):
    with running_stack(tmp_path, platform={"cors_allowed_origins": [ORIGIN],
                                           "cors_allow_credentials": True}) as st:
        r = st.c.get("/health/live", headers={"Origin": ORIGIN})
        assert r.headers["access-control-allow-credentials"] == "true"
        assert r.headers["access-control-allow-origin"] == ORIGIN  # never '*' with credentials


@pytest.mark.parametrize("bad", ["*", "https://*.example.com", "example.com",
                                 "ftp://example.com", "https://example.com/app",
                                 "https://example.com?x=1"])
def test_wildcards_and_malformed_origins_are_rejected_at_startup(bad):
    with pytest.raises(ValidationError):
        PlatformSettings(cors_allowed_origins=[bad])


def test_origins_are_normalised_and_parsed_from_the_environment():
    s = PlatformSettings.from_env({
        "RAGOPTIMA_CORS_ALLOWED_ORIGINS": "https://A.example.com/, http://localhost:3000",
        "RAGOPTIMA_CORS_ALLOW_CREDENTIALS": "true"})
    assert s.cors_allowed_origins == ["https://a.example.com", "http://localhost:3000"]
    assert s.cors_allow_credentials is True
