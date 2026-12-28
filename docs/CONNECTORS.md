# Connectors

How RAGOptima talks to an existing RAG application. Everything here is implemented and tested
(`tests/test_connector_*.py`, `tests/test_blackbox_adapter.py`, `tests/test_adapters_registry_extensions.py`,
`tests/test_api_applications.py`) - the black-box tests run against a **real local HTTP server**, not mocks.

Limits first: connectors are used for connection tests, request previews, capability discovery,
configuration / search-space validation and baseline evaluations. Driving a full optimization study
(`/api/optimization/start`, `/api/jobs/optimization`) against a registered application is **not**
wired: the orchestration layer (Celery/Redis jobs, now merged) still runs studies against the
built-in simulated application and dataset. Related guides: [CONNECTOR_GUIDE.md](CONNECTOR_GUIDE.md)
(the `RAGAdapter` contract), [SECURITY.md](SECURITY.md), [DATASETS.md](DATASETS.md),
[API.md](API.md) and [ARCHITECTURE.md](../ARCHITECTURE.md) section 9.1.

## Application types

`GET /api/connectors/types`

| type | what | via API? |
|---|---|---|
| `synthetic` | the simulated legal RAG (the demo) | built in, read-only |
| `blackbox_http` | any HTTP endpoint described by a declarative spec | yes |
| `langchain` | operator-registered factory returning a LangChain `Runnable` (extra `langchain`) | references a registered factory by name |
| `llamaindex` | operator-registered factory returning a LlamaIndex query engine (extra `llamaindex`) | same |

## Black-box definition

```jsonc
POST /api/applications
{
  "name": "contracts-rag", "type": "blackbox_http",
  "spec": {
    "base_url": "https://rag.example.com/api",
    "request": {
      "method": "POST", "path": "/v1/query",
      "question_path": "input.question",          // where the question goes (GET: query-param name)
      "body_template": {"options": {"stream": false}},
      "query_params": {}                          // static query params
    },
    "response": {
      "answer_path": "data.answer",
      "documents_path": "data.sources",
      "document": {"id_path": "doc", "chunk_id_path": "chunk", "text_path": "content", "score_path": "sim"},
      "citations_path": "data.citations",
      "abstained_path": "data.abstained",
      "latency_ms_path": "meta.latency_ms",       // omit -> client-measured latency, labelled as such
      "input_tokens_path": "meta.usage.in", "output_tokens_path": "meta.usage.out",
      "metadata_paths": {"model": "meta.model"}
    },
    "auth": {"type": "bearer", "secret_ref": "env:RAG_API_KEY"},   // none|bearer|basic|api_key_header|api_key_query
    "headers": {"X-Tenant": "acme"},
    "parameters": {
      "top_k":              {"target": "body",   "path": "options.k"},
      "retrieval_strategy": {"target": "body",   "path": "options.mode",
                             "value_map": {"dense": "vector", "sparse": "keyword", "hybrid": "mix", "multi_query": "mq"}},
      "bm25_weight":        {"target": "query",  "path": "alpha"},
      "chunk_size":         {"target": "header", "path": "X-Chunk-Size", "mode": "reindex"},
      "embedding_model":    {"path": "embedding", "mode": "infrastructure"}
    },
    "baseline_configuration": {"top_k": 5},      // declared current values (not verified)
    "health":    {"path": "/health"},
    "discovery": {"path": "/capabilities", "supported_parameters_path": "caps.params",
                  "current_configuration_path": "caps.current"},
    "timeouts": {"connect_seconds": 5, "read_seconds": 30, "total_seconds": 60},
    "retries":  {"max_retries": 2, "backoff_seconds": 0.25, "backoff_multiplier": 2,
                 "max_backoff_seconds": 10, "retry_on_status": [429, 502, 503, 504], "retry_on_timeout": true},
    "limits":   {"max_request_bytes": 1048576, "max_response_bytes": 5242880, "max_documents": 100},
    "custom_parameters": [],                      // ParameterDefinitions for app-specific knobs
    "simulated": false                            // set true for mocks so results are labelled SIMULATED
  }
}
```

* **Path language** (`connectors/paths.py`): `a.b`, `a[0]`, `a[-1]`, `a[*]` (reads only), `['odd key']`.
  Max 200 chars / 16 segments. Anything else is a validation error; nothing is evaluated.
* **Parameter modes**: `per_request` (sent every query), `reindex` (sent every query, flagged as
  needing a re-index that the application must perform - RAGOptima never triggers indexing),
  `infrastructure` (reported, never tuned, never sent).
* Only *active* parameters are sent (`bm25_weight` is sent only for `hybrid`).
* **Validation at save time** (`POST /api/connectors/validate` previews it without saving): unknown
  parameters, dependency closure (a mapped `reranker_candidate_pool` needs a mapped `reranker_enabled`),
  two parameters writing the same field (or the question's field), incomplete/invalid `value_map`,
  GET with a body, invalid baseline values, forbidden/credential-looking static headers, bad paths,
  egress-policy pre-check of the URL (no DNS at save time).
* **Capabilities** (`GET /api/applications/{id}/capabilities?live=`): supported / unsupported (with a
  reason per parameter) / requires-reindex / infrastructure. `live=true` runs discovery, which can only
  *narrow* the declared set.
* **Connection test** (`POST /api/applications/{id}/test-connection`, optional `{"query": "..."}`):
  steps `definition -> egress_policy -> credentials -> capability_discovery -> health -> sample_query`,
  each with ok/detail/error_code/duration. The result (minus capabilities) is stored on the
  application and cleared when its spec changes. A missing health endpoint is reported as
  "reachability NOT verified", never as healthy-and-verified.
* **Request preview** (`POST /api/applications/{id}/preview-request`): the exact method/URL/query/
  headers/body that would be sent for a query and configuration, credentials masked. Nothing is sent.

## Security model

Egress policy (server configuration - `Settings.egress_*` / `ragoptima serve --egress-*`; a connector
definition cannot loosen it):

| setting | default | meaning |
|---|---|---|
| `egress_allow_insecure_http` | false | allow `http://` |
| `egress_allow_private_networks` | false | allow loopback/RFC1918/CGNAT. Link-local, multicast, reserved, unspecified and metadata addresses stay blocked |
| `egress_allowed_hosts` | empty | if set, only these hosts (`*.example.com` supported) |
| `egress_trusted_internal_hosts` | empty | exempt these hosts from the *private* check only |
| `egress_allowed_ports` | any | port allow-list |

Per request: resolve -> every address must pass -> connect to the validated IP (Host/SNI kept) ->
no redirects, no env proxies, no compression -> size and time limits. Details and test coverage:
ARCHITECTURE.md section 9.1. Secrets are references, never values (inline secrets are rejected):

| reference | resolves to |
|---|---|
| `env:NAME` | the server's environment variable `NAME`. Variables starting with `RAGOPTIMA_` (the platform's own keys and database URL) can never be referenced; `RAGOPTIMA_CONNECTOR_ENV_ALLOWLIST` (exact names or `PREFIX*`) restricts the rest |
| `conn:NAME#KEY` | field `KEY` of the encrypted connection settings `NAME` (`PUT /api/connection-settings/NAME`) of **the tenant that owns the application** - never another tenant's. Needs `RAGOPTIMA_ENCRYPTION_KEYS` |

```json
"auth": {"type": "bearer", "secret_ref": "conn:prod-rag#api_key"}
```

References are resolved just-in-time when the adapter connects; plaintext is never returned, stored
in the application, previewed (`***`), audited or written to an error message (resolved values are
scrubbed). A missing connection, field or key produces an error that names the reference only.
The same resolver is used by connection tests, baselines and optimization studies/jobs, including
in Celery workers (which read `RAGOPTIMA_*` and the database; their egress policy comes from
`RAGOPTIMA_EGRESS_*`).

Known limits: the guard is application-level (use network egress filtering too); a pooled connection
is reused per adapter instance (one host per adapter); `Retry-After` HTTP-dates are ignored (numeric
seconds only); the `application_reported` latency/tokens are whatever the application says.

## LangChain / LlamaIndex

```python
from ragoptima.adapters.registry import BuildContext, ExtensionFactory
from ragoptima.api.app import AppOverrides, create_app

fac = ExtensionFactory(name="legal-chain", build=lambda cfg: my_runnable(cfg["top_k"]),
                       parameters=["top_k"], baseline={"top_k": 4})
app = create_app(settings, AppOverrides(extension_factories={"legal-chain": fac}))
# then: POST /api/applications {"type": "langchain", "spec": {"kind": "langchain", "factory": "legal-chain"}}
```

Without `pip install 'ragoptima[langchain]'` the adapter raises `ExtensionNotAvailableError`
("... pip install 'ragoptima[langchain]'"); `GET /api/connectors/types` shows `available: false` with
the reason. These adapters were exercised in tests with real `langchain-core` / `llama-index-core`
objects, **not** against a real LLM or vector store.
