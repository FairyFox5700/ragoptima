"""SSRF-hardened HTTP client used by connectors.

Per request: validate the URL against the :class:`EgressPolicy`, resolve it ourselves, then connect
to the *validated IP address* (with the original ``Host`` header and TLS SNI/hostname checking), so
a DNS answer that changes between validation and connection (DNS rebinding) cannot redirect the
request. Redirects are never followed, environment proxies are ignored, compressed responses are
refused (no decompression bombs), request/response sizes are capped and a total deadline bounds
slow-drip responses.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from ragoptima.adapters.base import AdapterError
from ragoptima.connectors.spec import TimeoutConfig
from ragoptima.connectors.ssrf import EgressPolicy, Resolver, SSRFError, resolve_target

USER_AGENT = "RAGOptima-Connector/0.1"


class ConnectorError(AdapterError):
    """Transport-level failure. ``code`` is machine readable (timeout, connect_failed,
    ssrf_blocked, redirect_blocked, request_too_large, response_too_large, ...)."""

    def __init__(self, message: str, code: str, retryable: bool = False) -> None:
        super().__init__(message, retryable=retryable)
        self.code = code


@dataclass
class HTTPResult:
    status: int
    headers: dict[str, str]
    body: bytes
    elapsed_ms: float
    extra: dict[str, Any] = field(default_factory=dict)


def with_query(url: str, params: Mapping[str, str]) -> str:
    if not params:
        return url
    parts = urlsplit(url)
    existing = parse_qsl(parts.query, keep_blank_values=True)
    query = urlencode([*existing, *params.items()])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


class SafeHTTPClient:
    def __init__(
        self,
        policy: EgressPolicy,
        *,
        resolver: Resolver | None = None,
        transport: httpx.BaseTransport | None = None,
        clock: Any = time.monotonic,
    ) -> None:
        self.policy = policy
        self._resolver = resolver
        self._transport = transport
        self._clock = clock
        self._client: httpx.Client | None = None
        self._client_lock = threading.Lock()

    def _get_client(self) -> httpx.Client:
        """One pooled client per SafeHTTPClient (building the TLS context per request is slow).
        Redirects/proxies/env are disabled; timeouts are passed per request."""
        with self._client_lock:
            if self._client is None:
                self._client = httpx.Client(transport=self._transport, follow_redirects=False,
                                            trust_env=False)
            return self._client

    def close(self) -> None:
        with self._client_lock:
            if self._client is not None:
                self._client.close()
                self._client = None

    def check(self, url: str) -> None:
        """Validate ``url`` against the egress policy without sending anything."""
        try:
            resolve_target(url, self.policy, self._resolver)
        except SSRFError as e:
            raise ConnectorError(str(e), "ssrf_blocked") from None

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        timeouts: TimeoutConfig,
        max_request_bytes: int,
        max_response_bytes: int,
    ) -> HTTPResult:
        content: bytes | None = None
        if json_body is not None:
            try:
                content = json.dumps(json_body, separators=(",", ":"), allow_nan=False).encode()
            except (TypeError, ValueError) as e:
                raise ConnectorError(f"request body is not valid JSON: {e}", "invalid_request") from None
            if len(content) > max_request_bytes:
                raise ConnectorError(
                    f"request body is {len(content)} bytes, above the {max_request_bytes}-byte limit",
                    "request_too_large")
        try:
            target = resolve_target(url, self.policy, self._resolver)
        except SSRFError as e:
            raise ConnectorError(str(e), "ssrf_blocked") from None

        hdrs: dict[str, str] = {"User-Agent": USER_AGENT, "Accept": "application/json",
                                "Accept-Encoding": "identity", **dict(headers or {})}
        if content is not None:
            hdrs["Content-Type"] = "application/json"
        hdrs["Host"] = target.host_header

        deadline = self._clock() + timeouts.total_seconds
        last_exc: ConnectorError | None = None
        for addr in target.addresses:
            host = f"[{addr}]" if ":" in addr else addr
            pinned = f"{target.scheme}://{host}:{target.port}{target.path_and_query}"
            try:
                return self._send(method, pinned, hdrs, content, target.host, timeouts, deadline,
                                  max_response_bytes)
            except ConnectorError as e:
                if e.code != "connect_failed":
                    raise
                last_exc = e
        assert last_exc is not None
        raise last_exc

    def _send(self, method: str, pinned_url: str, headers: dict[str, str], content: bytes | None,
              sni_host: str, timeouts: TimeoutConfig, deadline: float,
              max_response_bytes: int) -> HTTPResult:
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise ConnectorError("total request deadline exceeded", "timeout", retryable=True)
        timeout = httpx.Timeout(connect=min(timeouts.connect_seconds, remaining),
                                read=min(timeouts.read_seconds, remaining),
                                write=min(timeouts.read_seconds, remaining),
                                pool=min(timeouts.connect_seconds, remaining))
        started = self._clock()
        client = self._get_client()
        try:
            with client.stream(method, pinned_url, headers=headers, content=content,
                               timeout=timeout, extensions={"sni_hostname": sni_host}) as resp:
                status = resp.status_code
                if 300 <= status < 400:
                    raise ConnectorError(
                        f"the server answered HTTP {status} (redirect); redirects are never "
                        "followed - configure the final URL", "redirect_blocked")
                if resp.headers.get("content-encoding", "identity").lower() not in ("identity", ""):
                    raise ConnectorError("compressed responses are not accepted", "invalid_response")
                declared = resp.headers.get("content-length")
                if declared is not None and declared.isdigit() and int(declared) > max_response_bytes:
                    raise ConnectorError(
                        f"response is {declared} bytes, above the {max_response_bytes}-byte limit",
                        "response_too_large")
                chunks: list[bytes] = []
                size = 0
                for chunk in resp.iter_raw():
                    size += len(chunk)
                    if size > max_response_bytes:
                        raise ConnectorError(
                            f"response exceeds the {max_response_bytes}-byte limit",
                            "response_too_large")
                    chunks.append(chunk)
                    if self._clock() > deadline:
                        raise ConnectorError("total request deadline exceeded while reading "
                                             "the response", "timeout", retryable=True)
                elapsed = (self._clock() - started) * 1000
                return HTTPResult(status=status, headers={k.lower(): v for k, v in resp.headers.items()},
                                  body=b"".join(chunks), elapsed_ms=elapsed)
        except httpx.TimeoutException as e:
            raise ConnectorError(f"request timed out ({type(e).__name__})", "timeout",
                                 retryable=True) from None
        except httpx.ConnectError:
            raise ConnectorError("could not connect to the application", "connect_failed",
                                 retryable=True) from None
        except httpx.TooManyRedirects:  # pragma: no cover - redirects disabled
            raise ConnectorError("too many redirects", "redirect_blocked") from None
        except httpx.HTTPError as e:
            raise ConnectorError(f"HTTP transport error ({type(e).__name__})", "transport_error",
                                 retryable=True) from None
