"""Declarative black-box HTTP connector definition.

A connector is *data*: where to call, how to place the question and each tunable parameter into
the request, and which response fields hold the answer / documents / usage. There is no code,
no templating language and no script hook; unknown fields are rejected. Secrets are references
(``env:NAME`` or ``conn:NAME#KEY``), never values. See :mod:`ragoptima.connectors.paths` for the path language and
:mod:`ragoptima.connectors.ssrf` for the (server-side) egress policy that governs the URL.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal
from urllib.parse import unquote

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ragoptima.config.registry import ConfigurationRegistry, ParameterDefinition, ParamValue
from ragoptima.connectors.paths import PathError, validate_path
from ragoptima.connectors.secrets import SECRET_REF_PATTERN
from ragoptima.connectors.ssrf import SSRFError, parse_url

_TOKEN = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_QUERY_NAME = re.compile(r"^[A-Za-z0-9_.\-\[\]]{1,64}$")
_URL_PATH = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$")
FORBIDDEN_HEADERS = frozenset({
    "host", "content-length", "transfer-encoding", "connection", "upgrade", "te", "trailer",
    "proxy-authorization", "proxy-connection", "authorization", "cookie", "expect", "keep-alive",
    "accept-encoding",
})
SENSITIVE_HEADER_HINT = re.compile(r"(?i)(key|token|secret|passw|auth|credential|signature)")
MAX_STATIC_HEADERS = 20
MAX_TEMPLATE_BYTES = 65_536
JSONScalar = str | int | float | bool | None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SpecValidationError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def _check_path(path: str, what: str, allow_wildcard: bool = False) -> str:
    try:
        validate_path(path, allow_wildcard=allow_wildcard)
    except PathError as e:
        raise ValueError(f"{what}: {e}") from None
    return path


def _check_url_path(path: str, what: str) -> str:
    if not _URL_PATH.match(path) or path.startswith("//") or ".." in unquote(path).split("/"):
        raise ValueError(f"{what}: must be an absolute path like /v1/query without '..' or "
                         "query string")
    return path


class AuthConfig(_Strict):
    type: Literal["none", "bearer", "basic", "api_key_header", "api_key_query"] = "none"
    secret_ref: str | None = Field(default=None, description="env:NAME reference, never a value")
    username: str | None = None
    header_name: str = "X-API-Key"
    query_param: str = "api_key"

    @model_validator(mode="after")
    def _check(self) -> AuthConfig:
        if self.type == "none":
            if self.secret_ref is not None:
                raise ValueError("auth.secret_ref given but auth.type is 'none'")
            return self
        if self.secret_ref is None or not SECRET_REF_PATTERN.match(self.secret_ref):
            raise ValueError("auth.secret_ref must be a reference like env:MY_API_KEY or conn:NAME#KEY - secret "
                             "values are never accepted in a connector definition")
        if self.type == "basic" and not self.username:
            raise ValueError("auth.username is required for basic auth")
        if self.type == "api_key_header":
            if not _TOKEN.match(self.header_name) or self.header_name.lower() in FORBIDDEN_HEADERS:
                raise ValueError(f"auth.header_name {self.header_name!r} is not allowed")
        if self.type == "api_key_query" and not _QUERY_NAME.match(self.query_param):
            raise ValueError(f"auth.query_param {self.query_param!r} is not valid")
        return self


class TimeoutConfig(_Strict):
    connect_seconds: float = Field(default=5.0, gt=0, le=60)
    read_seconds: float = Field(default=30.0, gt=0, le=300)
    total_seconds: float = Field(default=60.0, gt=0, le=600)


class RetryConfig(_Strict):
    max_retries: int = Field(default=2, ge=0, le=5)
    backoff_seconds: float = Field(default=0.25, ge=0, le=30)
    backoff_multiplier: float = Field(default=2.0, ge=1, le=10)
    max_backoff_seconds: float = Field(default=10.0, ge=0, le=60)
    retry_on_status: list[int] = Field(default_factory=lambda: [429, 502, 503, 504])
    retry_on_timeout: bool = True
    respect_retry_after: bool = True

    @field_validator("retry_on_status")
    @classmethod
    def _statuses(cls, v: list[int]) -> list[int]:
        if any(not 400 <= s <= 599 for s in v):
            raise ValueError("retry_on_status entries must be 4xx/5xx status codes")
        return v


class LimitsConfig(_Strict):
    max_request_bytes: int = Field(default=1_048_576, ge=1, le=10_485_760)
    max_response_bytes: int = Field(default=5_242_880, ge=1, le=52_428_800)
    max_documents: int = Field(default=100, ge=1, le=1000)


class ParameterMapping(_Strict):
    """How one RAGOptima parameter is conveyed to the application.

    ``mode``: ``per_request`` (sent with every query), ``reindex`` (sent with every query, but the
    application must re-index for a new value to take effect - flagged as such) or
    ``infrastructure`` (cannot be changed through requests; declared so it is reported honestly,
    never tuned)."""

    target: Literal["body", "query", "header"] = "body"
    path: str
    value_map: dict[str, JSONScalar] = Field(default_factory=dict)
    mode: Literal["per_request", "reindex", "infrastructure"] = "per_request"

    @model_validator(mode="after")
    def _check(self) -> ParameterMapping:
        if self.target == "body":
            _check_path(self.path, "parameter path")
        elif self.target == "query":
            if not _QUERY_NAME.match(self.path):
                raise ValueError(f"query parameter name {self.path!r} is not valid")
        else:
            if not _TOKEN.match(self.path) or self.path.lower() in FORBIDDEN_HEADERS:
                raise ValueError(f"header name {self.path!r} is not allowed")
        return self


class RequestMapping(_Strict):
    method: Literal["POST", "PUT", "GET"] = "POST"
    path: str = "/"
    question_path: str = "query"
    body_template: dict[str, Any] = Field(default_factory=dict)
    query_params: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> RequestMapping:
        _check_url_path(self.path, "request.path")
        if self.method == "GET":
            if not _QUERY_NAME.match(self.question_path):
                raise ValueError("for GET, request.question_path is the query parameter name")
            if self.body_template:
                raise ValueError("GET requests cannot have a body_template")
        else:
            _check_path(self.question_path, "request.question_path")
        for k in self.query_params:
            if not _QUERY_NAME.match(k):
                raise ValueError(f"request.query_params: invalid name {k!r}")
        try:
            raw = json.dumps(self.body_template, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("request.body_template must be plain JSON") from None
        if len(raw) > MAX_TEMPLATE_BYTES:
            raise ValueError("request.body_template is too large")
        return self


class DocumentMapping(_Strict):
    id_path: str = "id"
    chunk_id_path: str | None = None
    text_path: str | None = "text"
    score_path: str | None = "score"

    @model_validator(mode="after")
    def _check(self) -> DocumentMapping:
        for name in ("id_path", "chunk_id_path", "text_path", "score_path"):
            v = getattr(self, name)
            if v is not None:
                _check_path(v, f"document.{name}")
        return self


class ResponseMapping(_Strict):
    answer_path: str
    documents_path: str | None = None
    document: DocumentMapping = Field(default_factory=DocumentMapping)
    citations_path: str | None = None
    abstained_path: str | None = None
    latency_ms_path: str | None = None
    input_tokens_path: str | None = None
    output_tokens_path: str | None = None
    metadata_paths: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> ResponseMapping:
        _check_path(self.answer_path, "response.answer_path")
        for name in ("documents_path", "abstained_path", "latency_ms_path", "input_tokens_path",
                     "output_tokens_path"):
            v = getattr(self, name)
            if v is not None:
                _check_path(v, f"response.{name}")
        if self.citations_path is not None:
            _check_path(self.citations_path, "response.citations_path", allow_wildcard=True)
        for k, v in self.metadata_paths.items():
            if not _TOKEN.match(k.replace("_", "-")):
                raise ValueError(f"response.metadata_paths: invalid key {k!r}")
            _check_path(v, f"response.metadata_paths[{k}]")
        if self.document.id_path and self.documents_path is None and any(
                getattr(self.document, n) for n in ("chunk_id_path",)):
            raise ValueError("response.document mapping needs response.documents_path")
        return self


class HealthSpec(_Strict):
    path: str = "/health"
    method: Literal["GET", "HEAD"] = "GET"
    expected_status: list[int] = Field(default_factory=lambda: [200])

    @field_validator("path")
    @classmethod
    def _p(cls, v: str) -> str:
        return _check_url_path(v, "health.path")


class DiscoverySpec(_Strict):
    """Optional capability discovery: the application tells us which parameters it supports."""

    path: str = "/capabilities"
    supported_parameters_path: str | None = None
    unsupported_parameters_path: str | None = None
    current_configuration_path: str | None = None

    @model_validator(mode="after")
    def _check(self) -> DiscoverySpec:
        _check_url_path(self.path, "discovery.path")
        if not (self.supported_parameters_path or self.unsupported_parameters_path
                or self.current_configuration_path):
            raise ValueError("discovery needs at least one of supported_parameters_path, "
                             "unsupported_parameters_path, current_configuration_path")
        for name in ("supported_parameters_path", "unsupported_parameters_path",
                     "current_configuration_path"):
            v = getattr(self, name)
            if v is not None:
                _check_path(v, f"discovery.{name}")
        return self


class BlackBoxConnectorSpec(_Strict):
    kind: Literal["blackbox_http"] = "blackbox_http"
    base_url: str
    description: str = ""
    # Declare true when the endpoint is a mock/simulation so results are labelled as such.
    simulated: bool = False
    request: RequestMapping = Field(default_factory=RequestMapping)
    response: ResponseMapping
    auth: AuthConfig = Field(default_factory=AuthConfig)
    headers: dict[str, str] = Field(default_factory=dict)
    timeouts: TimeoutConfig = Field(default_factory=TimeoutConfig)
    retries: RetryConfig = Field(default_factory=RetryConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    parameters: dict[str, ParameterMapping] = Field(default_factory=dict)
    custom_parameters: list[ParameterDefinition] = Field(default_factory=list)
    baseline_configuration: dict[str, ParamValue] = Field(default_factory=dict)
    health: HealthSpec | None = None
    discovery: DiscoverySpec | None = None

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        try:
            _, _, _, path = parse_url(v)
        except SSRFError as e:
            raise ValueError(str(e)) from None
        if "?" in path or "#" in v:
            raise ValueError("base_url must not contain a query string or fragment")
        return v.rstrip("/")

    @field_validator("headers")
    @classmethod
    def _headers(cls, v: dict[str, str]) -> dict[str, str]:
        if len(v) > MAX_STATIC_HEADERS:
            raise ValueError(f"at most {MAX_STATIC_HEADERS} static headers")
        for k, val in v.items():
            if not _TOKEN.match(k) or k.lower() in FORBIDDEN_HEADERS:
                raise ValueError(f"header {k!r} is not allowed (secrets belong in the auth block)")
            if SENSITIVE_HEADER_HINT.search(k):
                raise ValueError(f"header {k!r} looks like a credential; static headers are stored "
                                 "and returned in clear text - use the auth block with a secret_ref")
            if len(val) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in val):
                raise ValueError(f"header {k!r} has an invalid value")
        return v

    def url_for(self, path: str) -> str:
        return self.base_url + path

    def supported_ids(self) -> list[str]:
        return [pid for pid, m in self.parameters.items() if m.mode != "infrastructure"]

    def infrastructure_ids(self) -> list[str]:
        return [pid for pid, m in self.parameters.items() if m.mode == "infrastructure"]

    def reindex_ids(self) -> list[str]:
        return [pid for pid, m in self.parameters.items() if m.mode == "reindex"]


def value_key(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def build_registry(
    spec: BlackBoxConnectorSpec, base: ConfigurationRegistry
) -> ConfigurationRegistry:
    """The registry of what *this* connector can configure (subset of ``base`` + custom
    parameters). Raises :class:`SpecValidationError` listing every problem."""
    errors: list[str] = []
    try:
        full = base.extend(spec.custom_parameters)
    except ValueError as e:
        raise SpecValidationError([str(e)]) from None
    known = {p.id for p in full.parameters}
    for pid in spec.parameters:
        if pid not in known:
            errors.append(f"parameters.{pid}: unknown parameter (not in the registry or "
                          "custom_parameters)")
    supported = [pid for pid in spec.supported_ids() if pid in known]
    sub: ConfigurationRegistry | None = None
    if not errors:
        try:
            sub = full.subset(supported)
        except ValueError as e:
            errors.append(str(e))
    if sub is not None:
        for pid, m in spec.parameters.items():
            if m.mode == "infrastructure":
                continue
            p = sub.get(pid)
            if m.target == "body" and spec.request.method == "GET":
                errors.append(f"parameters.{pid}: GET requests have no body; use target query/header")
            for k in m.value_map:
                if p.type in ("categorical", "bool") and p.check_value(
                        _from_key(p, k)) is not None:
                    errors.append(f"parameters.{pid}.value_map: key {k!r} is not a valid value")
            if m.value_map and p.type in ("categorical", "bool"):
                missing = [c for c in (p.choices or (False, True)) if value_key(c) not in m.value_map]
                if missing:
                    errors.append(f"parameters.{pid}.value_map: no mapping for {missing}")
            elif m.value_map:
                errors.append(f"parameters.{pid}.value_map is only supported for "
                              "categorical/bool parameters")
        seen: dict[tuple[str, str], str] = {}
        qkey = ("query" if spec.request.method == "GET" else "body", spec.request.question_path)
        seen[qkey] = "the question"
        for pid in supported:
            m = spec.parameters[pid]
            key = (m.target, m.path.lower() if m.target == "header" else m.path)
            if key in seen:
                errors.append(f"parameters.{pid}: writes the same {m.target} field {m.path!r} as "
                              f"{seen[key]}")
            seen[key] = pid
        try:
            base_cfg = {k: v for k, v in spec.baseline_configuration.items()}
            unknown = [k for k in base_cfg
                       if k not in {p.id for p in sub.parameters} and k not in spec.infrastructure_ids()]
            if unknown:
                errors.append(f"baseline_configuration: parameters not configurable here: {unknown}")
            else:
                res = sub.validate({k: v for k, v in base_cfg.items() if k in {p.id for p in sub.parameters}})
                errors.extend(f"baseline_configuration: {e}" for e in res.errors)
        except Exception as e:  # noqa: BLE001
            errors.append(f"baseline_configuration: {e}")
    if errors:
        raise SpecValidationError(errors)
    assert sub is not None
    return sub


def _from_key(p: ParameterDefinition, key: str) -> Any:
    if p.type == "bool":
        return {"true": True, "false": False}.get(key, key)
    for c in p.choices or ():
        if value_key(c) == key:
            return c
    return key
