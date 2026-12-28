# Connector guide

A *connector* lets RAGOptima configure and query a RAG application. The contract is the
framework-independent `RAGAdapter` ABC. Shipped implementations: the simulated legal RAG
(`SyntheticRAGAdapter`), the declarative black-box HTTP adapter and the optional LangChain /
LlamaIndex adapters. This guide covers the contract, secrets handling and the safety rules an
adapter must follow; **[CONNECTORS.md](CONNECTORS.md)** documents the black-box spec, the egress
policy and the application/connection-test endpoints.

> **Scope note.** Connector definitions reference secrets as `env:NAME` or `conn:NAME#KEY`; the
> latter is a field of the caller's own tenant's Fernet-encrypted connection settings (section 2).
> Registered applications can be the target of optimization studies and background jobs
> (OPTIMIZATION_GUIDE.md, "Optimizing a registered application").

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

Black-box HTTP connectors need no code: reference the field from the definition and the platform
resolves it for the owning tenant when the adapter connects:

```json
"auth": {"type": "bearer", "secret_ref": "conn:prod-rag#api_key"}
```

For a hand-written adapter (connector construction time, never in a request handler's response path):

```python
secrets = platform.connections.reveal(tenant_id, "prod-rag")   # {"api_key": "sk-live-…"}
adapter = MyAppAdapter(config["url"], secrets["api_key"])
```

Properties: Fernet (AES-128-CBC + HMAC-SHA256) with key rotation (`RAGOPTIMA_ENCRYPTION_KEYS`,
first key encrypts, all decrypt, `ragoptima secrets rotate` re-encrypts); tenant-scoped;
creation/deletion audited with field *names* only; decryption needs the key, so a database
dump alone does not expose secrets. Requires the `manage` permission (admin role).

## 3. Outbound safety

A connector that calls arbitrary URLs is an SSRF vector. The black-box HTTP connector
(`ragoptima.connectors`) implements the controls below; see [CONNECTORS.md](CONNECTORS.md)
(*Security model*) for the settings and [SECURITY.md](SECURITY.md) for the threat model:

- resolve the hostname and **reject private, loopback, link-local and metadata-service
  addresses** (IPv4 and IPv6), with a server-level allow-list / trusted-host list for
  intentionally internal targets (`egress_*` settings; a connector definition cannot loosen them);
- enforce connect/read timeouts, response-size limits and a bounded retry policy;
- connect to the validated IP, never follow redirects, ignore environment proxies;
- run connection tests through the same code path as experiments.

Not done: a per-tenant allow-list (the policy is global), a dedicated `connection.test` audit
event (connection tests are recorded by the generic mutation audit and stored on the
application), and network-level egress filtering (the guard is application level).
Any *new* outbound connector must go through the same client and be reviewed as
security-sensitive.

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

## 5. Untested external integrations

| Integration | Status |
|---|---|
| Black-box HTTP connector against a real RAG service | tested only against a local HTTP server |
| LangChain / LlamaIndex adapters (extras) | tested with real `langchain-core` / `llama-index-core` objects, not a real LLM or vector store |
| Docker image build / compose runtime | written, statically validated, **not run** (see DEVELOPMENT.md §6) |
| OTLP export to a real collector | code path implemented; only in-memory exporters were exercised |
| Redis behind TLS / ACLs, managed PostgreSQL (RDS, Cloud SQL) | not tested; plain local servers only |
| Celery with a non-Redis broker (RabbitMQ, SQS) | not supported/tested |
| RAGAS + Ollama judge | covered only by mock-based tests |
