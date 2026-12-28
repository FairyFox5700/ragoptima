"""Black-box HTTP :class:`RAGAdapter` driven entirely by a declarative spec."""

from __future__ import annotations

import base64
import copy
import json
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from ragoptima.adapters.base import (
    AdapterError,
    ApplyResult,
    Capabilities,
    HealthStatus,
    RAGAdapter,
    RAGResponse,
    RetrievedDocument,
    TokenUsage,
    UnsupportedParameterError,
    ValidationOutcome,
)
from ragoptima.config.catalog import SPEC_PARAMETERS_NOT_MODELLED
from ragoptima.config.registry import ConfigurationRegistry, default_registry
from ragoptima.connectors.http import ConnectorError, HTTPResult, SafeHTTPClient, with_query
from ragoptima.connectors.paths import MISSING, get_all, get_value, set_value
from ragoptima.connectors.secrets import (
    EnvSecretResolver,
    SecretNotFoundError,
    SecretResolver,
    scrub,
)
from ragoptima.connectors.spec import (
    BlackBoxConnectorSpec,
    SpecValidationError,
    build_registry,
    value_key,
)
from ragoptima.connectors.ssrf import EgressPolicy, Resolver

log = logging.getLogger("ragoptima.connectors.blackbox")

MAX_METADATA_STRING = 1000
MAX_ERROR_SNIPPET = 200


def _json_safe(v: Any) -> Any:
    if isinstance(v, str):
        return v[:MAX_METADATA_STRING]
    if isinstance(v, bool | int | float) or v is None:
        return v
    try:
        text = json.dumps(v)
    except (TypeError, ValueError):
        return None
    return v if len(text) <= MAX_METADATA_STRING else text[:MAX_METADATA_STRING]


class BlackBoxHTTPAdapter(RAGAdapter):
    """Calls an arbitrary HTTP RAG endpoint.

    Honesty rules: only parameters that the spec maps (and, if discovery is configured, that the
    application reports as supported) are tunable; everything else is reported unsupported and
    :meth:`apply_configuration` raises instead of ignoring it. Latency is the application's own
    figure when the response maps one, otherwise client-measured and labelled as such.
    """

    def __init__(
        self,
        spec: BlackBoxConnectorSpec,
        *,
        policy: EgressPolicy | None = None,
        secrets: SecretResolver | None = None,
        base_registry: ConfigurationRegistry | None = None,
        resolver: Resolver | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.spec = spec
        self.policy = policy or EgressPolicy()
        self._secrets = secrets or EnvSecretResolver()
        self._base_registry = base_registry or default_registry()
        self._http = SafeHTTPClient(self.policy, resolver=resolver, transport=transport)
        self._sleep = sleep
        self.registry: ConfigurationRegistry = self._build_registry()
        self._supported: set[str] = {p.id for p in self.registry.parameters}
        self._unsupported_reasons: dict[str, str] = {}
        self._notes: list[str] = []
        self._baseline = self._initial_config()
        self._config: dict[str, Any] = dict(self._baseline)
        self._connected = False
        self._auth_secret: str | None = None
        self._meta: dict[str, Any] = {}
        self._requests_total = 0

    # ------------------------------------------------------------------ setup
    def _build_registry(self) -> ConfigurationRegistry:
        try:
            return build_registry(self.spec, self._base_registry)
        except SpecValidationError as e:
            raise AdapterError("invalid connector definition: " + "; ".join(e.errors)) from None

    def _initial_config(self) -> dict[str, Any]:
        return dict(self.registry.normalize(
            {k: v for k, v in self.spec.baseline_configuration.items() if k in self._supported}))

    def _secret_values(self) -> list[str]:
        return [self._auth_secret] if self._auth_secret else []

    def _scrub(self, text: str) -> str:
        return scrub(text, self._secret_values())

    def check_egress(self) -> None:
        """Validate the target against the egress policy (DNS resolution included)."""
        self._http.check(self.spec.base_url + self.spec.request.path)

    def resolve_credentials(self) -> None:
        if self.spec.auth.type != "none":
            assert self.spec.auth.secret_ref is not None
            try:
                self._auth_secret = self._secrets.resolve(self.spec.auth.secret_ref)
            except SecretNotFoundError as e:
                raise AdapterError(str(e)) from None

    def discover(self) -> None:
        if self.spec.discovery is not None:
            self._discover()

    def close(self) -> None:
        """Release pooled connections (safe to call repeatedly)."""
        self._http.close()

    def mark_connected(self) -> None:
        self._connected = True

    def connect(self) -> None:
        self.check_egress()
        self.resolve_credentials()
        self.discover()
        self._connected = True

    def masked_request_preview(self, query: str) -> dict[str, Any]:
        """The request that *would* be sent for ``query`` (nothing is sent); credentials masked."""
        body, qparams, headers = self.build_request(query)
        static_q = dict(self.spec.request.query_params)
        auth_h = {k: "***" for k in self._auth_headers()} or (
            {self.spec.auth.header_name: "***"} if self.spec.auth.type == "api_key_header" else
            {"Authorization": "***"} if self.spec.auth.type in ("bearer", "basic") else {})
        auth_q = {self.spec.auth.query_param: "***"} if self.spec.auth.type == "api_key_query" else {}
        return {
            "method": self.spec.request.method,
            "url": self.spec.url_for(self.spec.request.path),
            "query": {**static_q, **qparams, **auth_q},
            "headers": {**self.spec.headers, **auth_h, **headers,
                        **({"Content-Type": "application/json"} if body is not None else {})},
            "body": body,
        }

    def _auth_headers(self) -> dict[str, str]:
        a, secret = self.spec.auth, self._auth_secret
        if a.type == "bearer" and secret:
            return {"Authorization": f"Bearer {secret}"}
        if a.type == "basic" and secret:
            token = base64.b64encode(f"{a.username}:{secret}".encode()).decode()
            return {"Authorization": f"Basic {token}"}
        if a.type == "api_key_header" and secret:
            return {a.header_name: secret}
        return {}

    def _auth_query(self) -> dict[str, str]:
        if self.spec.auth.type == "api_key_query" and self._auth_secret:
            return {self.spec.auth.query_param: self._auth_secret}
        return {}

    # ------------------------------------------------------------------ transport
    def _call(self, method: str, path: str, *, query: Mapping[str, str] | None = None,
              headers: Mapping[str, str] | None = None, body: Any = None,
              retries: bool = True) -> HTTPResult:
        spec = self.spec
        static_q = dict(spec.request.query_params) if path == spec.request.path else {}
        url = with_query(spec.url_for(path), {**static_q, **(query or {}), **self._auth_query()})
        hdrs = {**spec.headers, **self._auth_headers(), **(headers or {})}
        max_attempts = 1 + (spec.retries.max_retries if retries else 0)
        last: AdapterError | None = None
        for attempt in range(max_attempts):
            try:
                self._requests_total += 1
                res = self._http.request(
                    method, url, headers=hdrs, json_body=body, timeouts=spec.timeouts,
                    max_request_bytes=spec.limits.max_request_bytes,
                    max_response_bytes=spec.limits.max_response_bytes)
            except ConnectorError as e:
                msg = self._scrub(str(e))
                transient = e.retryable and (e.code != "timeout" or spec.retries.retry_on_timeout)
                last = ConnectorError(msg, e.code, retryable=False)
                if transient and attempt + 1 < max_attempts:
                    self._backoff(attempt, None)
                    continue
                if transient:
                    last = ConnectorError(f"{msg} (gave up after {attempt + 1} attempts)",
                                          e.code, retryable=False)
                raise last from None
            self._meta.update({"attempts": attempt + 1, "last_status": res.status})
            if res.status in spec.retries.retry_on_status and attempt + 1 < max_attempts:
                self._backoff(attempt, res.headers.get("retry-after"))
                continue
            return res
        raise last or AdapterError("request failed")  # pragma: no cover

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        r = self.spec.retries
        delay = min(r.max_backoff_seconds, r.backoff_seconds * r.backoff_multiplier**attempt)
        if r.respect_retry_after and retry_after and retry_after.strip().isdigit():
            delay = min(r.max_backoff_seconds, float(retry_after))
        if delay > 0:
            self._sleep(delay)

    def _json(self, res: HTTPResult, what: str) -> Any:
        ctype = res.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype and ctype != "application/json" and not ctype.endswith("+json"):
            raise AdapterError(f"{what}: expected a JSON response, got content-type {ctype!r}")

        def _bad_const(c: str) -> Any:
            raise ValueError(f"invalid JSON constant {c}")

        try:
            return json.loads(res.body.decode("utf-8"), parse_constant=_bad_const)
        except (ValueError, RecursionError, UnicodeDecodeError) as e:
            raise AdapterError(f"{what}: response is not valid JSON ({type(e).__name__})") from None

    def _fail_status(self, res: HTTPResult, what: str) -> AdapterError:
        snippet = self._scrub(res.body[:MAX_ERROR_SNIPPET].decode("utf-8", "replace")).strip()
        return AdapterError(f"{what}: HTTP {res.status}" + (f" - {snippet}" if snippet else ""))

    # ------------------------------------------------------------------ discovery / health
    def _discover(self) -> None:
        d = self.spec.discovery
        assert d is not None
        res = self._call("GET", d.path)
        if not 200 <= res.status < 300:
            raise self._fail_status(res, "capability discovery")
        doc = self._json(res, "capability discovery")
        if d.supported_parameters_path:
            listed = get_value(doc, d.supported_parameters_path)
            if listed is MISSING or not isinstance(listed, list):
                raise AdapterError("capability discovery: supported parameters not found at "
                                   f"{d.supported_parameters_path!r}")
            reported = {str(x) for x in listed}
            for pid in sorted(self._supported - reported):
                self._unsupported_reasons[pid] = "mapped in the connector but not reported as " \
                                                  "supported by the application (discovery)"
            self._supported &= reported
            self._notes.append("supported parameters were narrowed by the application's own "
                               "capability discovery")
        if d.unsupported_parameters_path:
            listed = get_value(doc, d.unsupported_parameters_path)
            if isinstance(listed, list):
                for pid in (str(x) for x in listed):
                    if pid in self._supported:
                        self._supported.discard(pid)
                        self._unsupported_reasons[pid] = "reported unsupported by the application"
        if d.current_configuration_path:
            cur = get_value(doc, d.current_configuration_path)
            if isinstance(cur, dict):
                known = {k: v for k, v in cur.items() if k in self._supported}
                merged = {**self._baseline, **known}
                if self.registry.validate(merged).valid:
                    self._baseline = dict(self.registry.normalize(merged))
                    self._config = dict(self._baseline)
                    self._notes.append("baseline configuration read from the application")
        self._rebuild_for_supported()

    def _rebuild_for_supported(self) -> None:
        """After discovery narrowed the supported set, keep the registry consistent."""
        ids = [p.id for p in self.registry.parameters if p.id in self._supported]
        dropped = [p.id for p in self.registry.parameters if p.id not in self._supported]
        for pid in list(ids):  # drop parameters whose controlling parameter was dropped
            if any(dep not in ids for dep in self.registry.get(pid).depends_on):
                ids.remove(pid)
                self._supported.discard(pid)
                self._unsupported_reasons[pid] = "its controlling parameter is not supported"
        if dropped or len(ids) != len(self.registry.parameters):
            self.registry = self.registry.subset(ids)
        self._baseline = {k: v for k, v in self._baseline.items() if k in self._supported}
        self._baseline = dict(self.registry.normalize(self._baseline))
        self._config = dict(self._baseline)

    def health_check(self) -> HealthStatus:
        h = self.spec.health
        if h is None:
            return HealthStatus(
                healthy=self._connected, simulated=self.spec.simulated, verified=False,
                detail="no health endpoint configured; the URL passed the egress policy but "
                       "reachability was NOT verified")
        try:
            res = self._call(h.method, h.path, retries=False)
        except AdapterError as e:
            return HealthStatus(healthy=False, simulated=self.spec.simulated, detail=str(e))
        ok = res.status in h.expected_status
        return HealthStatus(healthy=ok, simulated=self.spec.simulated,
                            detail=f"HTTP {res.status} in {res.elapsed_ms:.0f} ms")

    # ------------------------------------------------------------------ capabilities
    def get_capabilities(self) -> Capabilities:
        spec = self.spec
        supported = [p.id for p in self.registry.parameters]
        infra = spec.infrastructure_ids()
        known = {p.id for p in self._base_registry.extend(spec.custom_parameters).parameters}
        unsupported = sorted(
            (known | set(SPEC_PARAMETERS_NOT_MODELLED)) - set(supported) - set(infra))
        reasons = {pid: self._unsupported_reasons.get(
            pid, "no parameter mapping is declared in the connector definition")
            for pid in unsupported}
        reindex = [pid for pid in supported if spec.parameters[pid].mode == "reindex"
                   or self.registry.get(pid).requires_reindex]
        notes = list(self._notes)
        if reindex:
            notes.append("re-index parameters are sent with each request, but the application "
                         "itself must re-index; RAGOptima does not trigger indexing")
        return Capabilities(
            simulated=spec.simulated, supported_parameters=supported,
            unsupported_parameters=unsupported, requires_reindex=reindex,
            per_request=[p for p in supported if p not in reindex],
            requires_infrastructure_change=infra,
            retrieval_methods=list(self.registry.get("retrieval_strategy").choices or ())
            if "retrieval_strategy" in supported else [],
            unsupported_reasons=reasons, notes=notes,
        )

    # ------------------------------------------------------------------ configuration
    def get_configuration(self) -> dict[str, Any]:
        return dict(self._config)

    def _unsupported_in(self, values: Mapping[str, Any]) -> list[str]:
        return sorted(k for k in values if k not in self._supported)

    def validate_configuration(self, values: Mapping[str, Any]) -> ValidationOutcome:
        bad = self._unsupported_in(values)
        if bad:
            return ValidationOutcome(valid=False, errors=[
                f"{k}: not supported by this connector" for k in bad])
        res = self.registry.validate({**self._config, **values})
        return ValidationOutcome(valid=res.valid, errors=res.errors)

    def apply_configuration(self, values: Mapping[str, Any]) -> ApplyResult:
        bad = self._unsupported_in(values)
        if bad:
            why = "; ".join(f"{k}: {self._unsupported_reasons.get(k, 'no mapping declared')}"
                            for k in bad)
            raise UnsupportedParameterError(f"parameters not supported by this connector: {bad} ({why})")
        merged = {**self._config, **values}
        res = self.registry.validate(merged)
        if not res.valid:
            raise AdapterError("invalid configuration: " + "; ".join(res.errors))
        new = dict(self.registry.normalize(merged))
        reindex = self.registry.requires_reindex(self._config, new) or any(
            self.spec.parameters[p].mode == "reindex" and self._config.get(p) != new.get(p)
            for p in new)
        self._config = new
        return ApplyResult(applied=dict(values), requires_reindex=reindex)

    def reset_configuration(self) -> None:
        self._config = dict(self._baseline)

    # ------------------------------------------------------------------ execution
    def _encode(self, pid: str, value: Any) -> Any:
        m = self.spec.parameters[pid]
        if m.value_map:
            return m.value_map[value_key(value)]
        return value

    def build_request(self, query: str) -> tuple[Any, dict[str, str], dict[str, str]]:
        """Return ``(body, query_params, headers)`` for ``query`` and the current configuration."""
        req = self.spec.request
        body: Any = None
        qparams: dict[str, str] = {}
        headers: dict[str, str] = {}
        if req.method == "GET":
            qparams[req.question_path] = query
        else:
            body = copy.deepcopy(req.body_template)
            set_value(body, req.question_path, query)
        for pid in (p.id for p in self.registry.parameters):
            if not self.registry.is_active(pid, self._config):
                continue
            m = self.spec.parameters[pid]
            val = self._encode(pid, self._config[pid])
            if m.target == "body":
                set_value(body, m.path, val)
            else:
                text = ("true" if val else "false") if isinstance(val, bool) else str(val)
                (qparams if m.target == "query" else headers)[m.path] = text
        return body, qparams, headers

    def execute_query(self, query: str) -> RAGResponse:
        if not self._connected:
            raise AdapterError("adapter is not connected; call connect() first")
        body, qparams, headers = self.build_request(query)
        res = self._call(self.spec.request.method, self.spec.request.path, query=qparams,
                         headers=headers, body=body)
        if not 200 <= res.status < 300:
            raise self._fail_status(res, "query")
        return self._parse(self._json(res, "query"), res)

    def _parse(self, doc: Any, res: HTTPResult) -> RAGResponse:
        m, limits = self.spec.response, self.spec.limits
        warnings: list[str] = []
        answer_raw = get_value(doc, m.answer_path)
        if answer_raw is MISSING:
            raise AdapterError(f"response has no answer at path {m.answer_path!r}")
        if answer_raw is None:
            answer = ""
        elif isinstance(answer_raw, str):
            answer = answer_raw
        else:
            raise AdapterError(f"answer at {m.answer_path!r} must be a string, got "
                               f"{type(answer_raw).__name__}")

        docs: list[RetrievedDocument] = []
        if m.documents_path:
            items = get_value(doc, m.documents_path)
            if items is MISSING or items is None:
                items = []
            if not isinstance(items, list):
                raise AdapterError(f"documents at {m.documents_path!r} must be a list")
            if len(items) > limits.max_documents:
                warnings.append(f"documents truncated from {len(items)} to {limits.max_documents}")
                items = items[: limits.max_documents]
            dm = m.document
            for i, item in enumerate(items):
                raw_id = get_value(item, dm.id_path)
                if raw_id is MISSING or raw_id is None or isinstance(raw_id, dict | list):
                    raise AdapterError(f"document {i} has no id at path {dm.id_path!r}")
                doc_id = str(raw_id)
                chunk = get_value(item, dm.chunk_id_path) if dm.chunk_id_path else MISSING
                text = get_value(item, dm.text_path) if dm.text_path else MISSING
                score = get_value(item, dm.score_path) if dm.score_path else MISSING
                if text is MISSING or not isinstance(text, str):
                    text = ""
                    warnings.append(f"document {i} has no text")
                if isinstance(score, bool) or not isinstance(score, int | float):
                    score = 0.0
                docs.append(RetrievedDocument(
                    doc_id=doc_id,
                    chunk_id=str(chunk) if chunk not in (MISSING, None) else f"{doc_id}#{i}",
                    text=text, score=float(score)))

        citations: list[str] = []
        if m.citations_path:
            found = get_all(doc, m.citations_path)
            if len(found) == 1 and isinstance(found[0], list):
                found = found[0]
            citations = [str(c) for c in found if c is not None and not isinstance(c, dict | list)]

        abstained = False
        if m.abstained_path:
            v = get_value(doc, m.abstained_path)
            if v is not MISSING and v is not None:
                if not isinstance(v, bool):
                    raise AdapterError(f"abstained at {m.abstained_path!r} must be a boolean")
                abstained = v

        latency = res.elapsed_ms
        latency_source = "client_measured"
        if m.latency_ms_path:
            v = get_value(doc, m.latency_ms_path)
            if not isinstance(v, bool) and isinstance(v, int | float) and v >= 0:
                latency, latency_source = float(v), "application_reported"
            else:
                warnings.append("latency not reported by the application; using client-measured time")

        def _tokens(path: str | None) -> int | None:
            if not path:
                return None
            v = get_value(doc, path)
            if not isinstance(v, bool) and isinstance(v, int | float) and v >= 0:
                return int(v)
            return None

        tin, tout = _tokens(m.input_tokens_path), _tokens(m.output_tokens_path)
        extra = {k: _json_safe(get_value(doc, p, None)) for k, p in m.metadata_paths.items()}
        metadata: dict[str, Any] = {
            **extra, "latency_source": latency_source, "http_status": res.status,
            "attempts": self._meta.get("attempts", 1),
            "token_usage_reported": tin is not None or tout is not None,
            "client_measured_latency_ms": round(res.elapsed_ms, 3),
        }
        if warnings:
            metadata["warnings"] = warnings[:20]
        self._meta.update({"latency_source": latency_source, "requests_total": self._requests_total})
        return RAGResponse(
            answer=answer, retrieved_documents=docs, citations=citations, abstained=abstained,
            latency_ms=latency, latency_breakdown={"total": latency},
            token_usage=TokenUsage(input=tin or 0, output=tout or 0), metadata=metadata,
            simulated=self.spec.simulated)

    def get_execution_metadata(self) -> dict[str, Any]:
        return {**self._meta, "requests_total": self._requests_total,
                "simulated": self.spec.simulated}
