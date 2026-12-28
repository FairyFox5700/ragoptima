# Connector guide

A *connector* lets RAGOptima configure and query a RAG application. In this repository the
contract is the framework-independent `RAGAdapter` ABC; the simulated legal RAG is the only
shipped implementation. This guide covers what exists today (the contract, secrets handling,
the safety rules an adapter must follow) and what is **not** built.

> **Scope note.** The black-box HTTP connector, SSRF allow-list, connection-test endpoints and
> LangChain/LlamaIndex adapters are owned by a different work track and are **not in this
> branch**. Sections marked *(planned)* describe the intended shape so the security
> primitives built here (encrypted connection settings, audit, tenancy) line up with it.

## 1. The contract (`ragoptima.adapters.base.RAGAdapter`)

| Method | Responsibility |
|---|---|
| `connect()` / `health_check()` | open the integration; cheap liveness (`HealthStatus`) |
| `get_capabilities()` | `Capabilities`: `supported_parameters`, `unsupported_parameters`, `requires_reindex`, `per_request`, `requires_infrastructure_change`, providers, `simulated` |
| `get_configuration()` / `validate_configuration(values)` | current values; `ValidationOutcome(valid, errors)` without side effects |
| `apply_configuration(values)` | apply; **raise `UnsupportedParameterError` instead of ignoring** a parameter; returns `ApplyResult(applied, requires_reindex)` |
| `execute_query(query)` | `RAGResponse`: answer, retrieved documents (id, chunk id, text, score), citations, `abstained`, `latency_ms` (+ breakdown), `token_usage`, metadata, `simulated` |
| `get_execution_metadata()` / `reset_configuration()` | provenance for the run; back to defaults between experiments so runs never leak state |

Rules that keep optimisation honest:

1. **Declare, don't pretend.** A parameter missing from `supported_parameters` is rejected by
   `SearchSpace.validate` before any spend. Never accept-and-ignore.
2. **Raise `AdapterError(retryable=True)`** for transient failures (timeouts, 429/5xx). The
   runner retries those (`max_retries`, backoff); non-retryable errors become per-case errors,
   and a trial with ≥ 50% errors is recorded as *failed*, not scored.
3. **Report real latency and token usage.** Latency percentiles and cost are computed from
   them; set `simulated=True` only for simulations (propagates to every report).
4. **No shared mutable state between instances.** The job executor builds a fresh adapter per
   attempt (`make_service_factory`) and never shares one across threads.
5. **Reset on every run.** `ExperimentRunner.run` calls `reset_configuration()` then
   `apply_configuration()`; re-index parameters should be applied lazily/cached by the adapter.

Skeleton:

```python
from ragoptima.adapters.base import (RAGAdapter, Capabilities, HealthStatus, ValidationOutcome,
                                     ApplyResult, RAGResponse, AdapterError,
                                     UnsupportedParameterError)

class MyAppAdapter(RAGAdapter):
    SUPPORTED = {"top_k", "temperature", "system_prompt_version"}

    def __init__(self, base_url: str, api_key: str) -> None: ...
    def connect(self) -> None: ...                      # open session; raise AdapterError on failure
    def health_check(self) -> HealthStatus: ...
    def get_capabilities(self) -> Capabilities:
        return Capabilities(supported_parameters=sorted(self.SUPPORTED),
                            unsupported_parameters=["chunk_size", "embedding_model"],
                            requires_reindex=[])
    def apply_configuration(self, values):
        bad = set(values) - self.SUPPORTED
        if bad:
            raise UnsupportedParameterError(f"cannot configure {sorted(bad)}")
        ...
    def execute_query(self, query: str) -> RAGResponse: ...   # map the app's reply -> RAGResponse
```

Wire it by passing an `adapter_factory(world) -> RAGAdapter` to `OptimizationService`, or by
supplying a `service_factory` to `Platform`/`build_runtime` so background jobs use it.

## 2. Credentials: encrypted connection settings (built)

Never put an API key in `config_json`, an environment variable you echo, or a log line. Store it
with the encrypted, tenant-scoped store:

```bash
curl -X PUT localhost:8000/api/connection-settings/prod-rag -H "X-API-Key: $ADMIN_KEY" \
  -H 'content-type: application/json' -d '{
    "kind": "http", "config": {"url": "https://rag.example.com/query"},
    "secrets": {"api_key": "sk-live-…"}}'
# -> {"name":"prod-rag","config":{…},"secret_keys":["api_key"],…}   (values are never returned)
```

In code (connector construction time, never in a request handler's response path):

```python
secrets = platform.connections.reveal(tenant_id, "prod-rag")   # {"api_key": "sk-live-…"}
adapter = MyAppAdapter(config["url"], secrets["api_key"])
```

Properties: Fernet (AES-128-CBC + HMAC-SHA256) with key rotation (`RAGOPTIMA_ENCRYPTION_KEYS`,
first key encrypts, all decrypt, `ragoptima secrets rotate` re-encrypts); tenant-scoped;
creation/deletion audited with field *names* only; decryption needs the key, so a database
dump alone does not expose secrets. Requires the `manage` permission (admin role).

## 3. Outbound safety *(planned - not built)*

A connector that calls arbitrary URLs is an SSRF vector. When the HTTP connector lands it must:

- resolve the hostname and **reject private, loopback, link-local and metadata-service
  addresses** (IPv4 and IPv6, including after redirects), with an explicit per-tenant allow-list
  for intentionally internal targets;
- enforce connect/read timeouts, response-size limits and a bounded retry policy;
- send credentials only to the allow-listed origin, never follow redirects to another origin;
- run connection tests through the same code path as experiments, and write an audit event
  (`connection.test`) with the target host but no secrets.

None of this exists yet; today there are **no outbound connectors**, so there is no SSRF
surface in this branch. Treat the first connector PR as security-sensitive.

## 4. Testing a connector without the real service

- Unit-test mapping and error handling against `httpx.MockTransport` / a local `FastAPI` app.
- Test the *contract* with the same checks the simulated adapter passes (`test_synthetic_adapter.py`):
  unsupported parameters raise, `reset_configuration` restores defaults, two instances do not share
  state, `execute_query` is deterministic for identical input where the app is.
- Reliability: wrap the adapter in a flaky double (see `tests/test_runner.py::FlakyAdapter`) to
  prove retries, partial failure and cost caps behave.
- **Document what you could not test.** Anything that needs the live third-party service goes
  into the connector's README under "Untested against the real service" - this repository does
  the same for Docker and for the optional RAGAS judge.

## 5. Untested external integrations (this branch)

| Integration | Status |
|---|---|
| Docker image build / compose runtime | written, statically validated, **not run** (see DEVELOPMENT.md §6) |
| OTLP export to a real collector | code path implemented; only in-memory exporters were exercised |
| Redis behind TLS / ACLs, managed PostgreSQL (RDS, Cloud SQL) | not tested; plain local servers only |
| Celery with a non-Redis broker (RabbitMQ, SQS) | not supported/tested |
| RAGAS + Ollama judge | covered only by mock-based tests |
