# Configuration guide

Two kinds of configuration exist and should not be confused:

1. **Platform configuration** - how RAGOptima itself runs (database, workers, auth, limits,
   telemetry). Set with `RAGOPTIMA_*` environment variables. This page.
2. **RAG configuration** - the parameters being optimised (chunk size, top-k, ...), their
   ranges, objectives and budgets. See [OPTIMIZATION_GUIDE.md](OPTIMIZATION_GUIDE.md); the
   parameter table is reproduced below.

## 1. Platform settings (`RAGOPTIMA_*`)

Every variable maps to a field of `ragoptima.settings.PlatformSettings` (validated at start-up;
unknown/invalid values fail fast). Empty values are ignored. The defaults reproduce the
milestone-1 local behaviour: **inline execution, no authentication, SQLite**.

| Variable | Default | Meaning |
|---|---|---|
| `RAGOPTIMA_EXECUTION_BACKEND` | `inline` | `inline` = run jobs synchronously in the API process (local fallback); `thread` = bounded in-process pool; `celery` = Redis + worker processes (production) |
| `RAGOPTIMA_REDIS_URL` | `unset` | Redis for the Celery broker and the shared rate limiter |
| `RAGOPTIMA_CELERY_BROKER_URL` | `unset` | Override the broker URL (defaults to `redis_url`) |
| `RAGOPTIMA_CELERY_QUEUE` | `ragoptima` | Celery queue name used by API and workers |
| `RAGOPTIMA_MAX_CONCURRENT_JOBS` | `2` | Global cap on jobs running at once (enforced atomically at claim time); also the default Celery worker concurrency |
| `RAGOPTIMA_MAX_CONCURRENT_JOBS_PER_TENANT` | `1` | Per-tenant cap on running jobs (must be <= the global cap) |
| `RAGOPTIMA_MAX_QUEUED_JOBS_PER_TENANT` | `20` | Queue depth per tenant; beyond it submits get `429 queue_full` |
| `RAGOPTIMA_JOB_MAX_ATTEMPTS` | `3` | Attempts per job for transient failures (a user resume restarts the budget) |
| `RAGOPTIMA_JOB_RETRY_BACKOFF_SECONDS` | `5.0` | Base of the exponential retry backoff (`base * 2^(attempt-1)`) |
| `RAGOPTIMA_JOB_LEASE_SECONDS` | `120.0` | A running job with no heartbeat for this long is considered orphaned and recovered |
| `RAGOPTIMA_JOB_HEARTBEAT_SECONDS` | `15.0` | Heartbeat period of a running job (keep it well below the lease) |
| `RAGOPTIMA_OPTUNA_STORAGE_URL` | `unset` | Shared Optuna storage so any worker can resume any study. **Must be a different database from the application's** (Optuna owns tables named `studies`/`trials`). Unset: per-study SQLite file under `DATA_DIR/optuna` (single node) |
| `RAGOPTIMA_AUTO_CREATE_SCHEMA` | `unset` | `create_all` on start. Unset = true for SQLite, false otherwise (use `ragoptima db upgrade`) |
| `RAGOPTIMA_AUTH_MODE` | `disabled` | `disabled` (anonymous platform admin; local only) or `api_key` |
| `RAGOPTIMA_BOOTSTRAP_ADMIN_KEY` | `unset` | Static platform-admin key for first-time setup / automation; prefer minting DB keys and rotating this |
| `RAGOPTIMA_KEY_HASH_SECRET` | `(secret)` | Server-side secret (HMAC) for stored API-key hashes. **Startup is refused with auth on while this is the default/placeholder.** Changing it invalidates all DB keys |
| `RAGOPTIMA_ENCRYPTION_KEYS` | `unset` | Comma-separated Fernet keys for connection secrets; the first encrypts, all decrypt (rotation). `ragoptima secrets generate-key` |
| `RAGOPTIMA_CORS_ALLOWED_ORIGINS` | empty (CORS **off**) | Comma-separated explicit origins (`https://studio.example.com`; scheme + host[:port], no wildcard, no path - invalid values refuse startup). Only listed origins get CORS headers; preflights are answered without credentials |
| `RAGOPTIMA_CORS_ALLOW_CREDENTIALS` | `False` | Send `Access-Control-Allow-Credentials: true` (cookies/Authorization from the browser). The API authenticates with `X-API-Key`/Bearer headers, so you normally leave this off |
| `RAGOPTIMA_CORS_MAX_AGE_SECONDS` | `600` | Preflight cache lifetime |
| `RAGOPTIMA_EGRESS_ALLOW_PRIVATE_NETWORKS` | `False` | Connector egress policy for **workers** (the API also accepts `ragoptima serve --egress-*`; both sources are combined). Allow loopback/RFC1918 targets |
| `RAGOPTIMA_EGRESS_ALLOW_INSECURE_HTTP` | `False` | Allow `http://` connector targets |
| `RAGOPTIMA_EGRESS_ALLOWED_HOSTS` / `_TRUSTED_INTERNAL_HOSTS` / `_ALLOWED_PORTS` | empty | Comma-separated host allow-list, hosts exempt from the private-network check, port allow-list |
| `RAGOPTIMA_CONNECTOR_ENV_ALLOWLIST` | `unset` | Which `env:NAME` secret references connectors may use (comma-separated exact names or `PREFIX*`). Unset: any variable except `RAGOPTIMA_*` (the platform's own secrets are never referencable) |
| `RAGOPTIMA_RATE_LIMIT_ENABLED` | `True` | Per-credential/IP rate limiting (health endpoints exempt) |
| `RAGOPTIMA_RATE_LIMIT_PER_MINUTE` | `600` | Sustained requests/min per key (or per IP when unauthenticated) |
| `RAGOPTIMA_RATE_LIMIT_BURST` | `60` | Token-bucket burst (local limiter). With Redis configured a fixed 60 s window of `per_minute` is used instead, shared by all API replicas |
| `RAGOPTIMA_TRUST_PROXY_HEADERS` | `False` | Use the first `X-Forwarded-For` hop as the client IP (only behind a trusted proxy) |
| `RAGOPTIMA_JOB_RETENTION_DAYS` | `unset` | Delete finished jobs older than N days (empty = keep) |
| `RAGOPTIMA_CASE_RETENTION_DAYS` | `unset` | Scrub free text in per-case results/evaluations older than N days; ids and numeric metrics are kept |
| `RAGOPTIMA_AUDIT_RETENTION_DAYS` | `unset` | Delete audit events older than N days (breaks nothing: the oldest survivor becomes the chain anchor) |
| `RAGOPTIMA_REDACT_PII` | `True` | Redact PII/secrets in audit details and log lines |
| `RAGOPTIMA_OTEL_ENABLED` | `False` | Enable OpenTelemetry traces + metrics (FastAPI spans, `job.run` spans, counters/histograms) |
| `RAGOPTIMA_OTEL_SERVICE_NAME` | `ragoptima` | `service.name` resource attribute |
| `RAGOPTIMA_OTEL_EXPORTER_OTLP_ENDPOINT` | `unset` | OTLP/HTTP base URL, e.g. `http://otel-collector:4318` (`/v1/traces` and `/v1/metrics` are appended) |
| `RAGOPTIMA_OTEL_CONSOLE_EXPORTER` | `False` | Also print spans to stdout (debugging) |
| `RAGOPTIMA_LOG_JSON` | `False` | JSON-lines logs with `request_id` |
| `RAGOPTIMA_LOG_LEVEL` | `INFO` | Root log level |

Application-level variables read by the CLI (not part of `PlatformSettings`):

| Variable | Default | Meaning |
|---|---|---|
| `RAGOPTIMA_DATABASE_URL` | `sqlite:///$DATA_DIR/ragoptima.db` | SQLAlchemy URL. PostgreSQL: `postgresql+psycopg://user:pass@host:5432/db` (bare `postgresql://` is mapped to the psycopg 3 driver) |
| `RAGOPTIMA_DATA_DIR` | `./data` | Local files: SQLite DB, per-study Optuna SQLite files |
| `RAGOPTIMA_API_KEY` | unset | Legacy single key (`--api-key`): behaves like the bootstrap admin key |
| `RAGOPTIMA_WORLD_SEED` | `7` | Seed of the simulated corpus |
| `RAGOPTIMA_BEAT_SCHEDULE_FILE` | `$TMPDIR/ragoptima-beat-schedule` | Celery beat state file |

### Validation rules enforced at start-up

- `execution_backend=celery` requires `redis_url` or `celery_broker_url`.
- `max_concurrent_jobs_per_tenant <= max_concurrent_jobs`.
- `auth_mode=api_key` with the default/placeholder `key_hash_secret`, or a bootstrap/encryption
  key still containing `CHANGE_ME`, **refuses to start** (`insecure_defaults()`).
- A non-SQLite database must be at the current Alembic revision for `/health/ready` to pass.

## 2. Deployment profiles

| Profile | Database | Execution | Auth | When |
|---|---|---|---|---|
| Local / demo (default) | SQLite | `inline` (synchronous) | disabled | laptop, tests, `ragoptima demo` |
| Single node | SQLite or PostgreSQL | `thread` | `api_key` | one process, background jobs, no Redis |
| Production | PostgreSQL + separate Optuna DB | `celery` + Redis, N workers, 1 beat | `api_key`, TLS-terminating proxy in front | multi-user, long experiments |

```mermaid
flowchart LR
    subgraph clients
      U[Users / CI / UI]
    end
    U -->|HTTPS| P[Reverse proxy<br/>TLS, X-Forwarded-For]
    P --> API[stack-api x N<br/>FastAPI + guard + rate limit]
    API -->|enqueue job id| R[(Redis<br/>broker + rate limiter)]
    R --> W[worker x M<br/>Celery, concurrency = MAX_CONCURRENT_JOBS]
    B[beat x 1<br/>recovery every 60s<br/>retention every 6h] --> R
    API --> PG[(PostgreSQL<br/>app schema via Alembic<br/>jobs · studies · trials · audit · keys)]
    W --> PG
    W --> OP[(PostgreSQL<br/>ragoptima_optuna<br/>Optuna storage)]
    API -.OTLP.-> OT[OpenTelemetry collector]
    W -.OTLP.-> OT
```

Scaling rules of thumb: API replicas are stateless (point them at the same Redis so the rate
limit is shared); add workers for throughput - `RAGOPTIMA_MAX_CONCURRENT_JOBS` still bounds the
cluster-wide number of running jobs and `…_PER_TENANT` keeps one tenant from monopolising it;
run **exactly one** beat.

## 3. Docker Compose

See the header of `docker-compose.yml` and `.env.stack.example`.

```bash
docker compose up --build                                    # local profile-less `api` (SQLite, no auth, loopback only)
cp .env.stack.example .env.stack && $EDITOR .env.stack        # replace every CHANGE_ME
docker compose --profile stack up --build -d                  # postgres, redis, migrate, stack-api, worker, beat
docker compose --profile stack up -d --scale worker=3         # more workers
docker compose --profile demo run --rm demo                   # one-shot CLI demo
```

Health checks: postgres `pg_isready`; redis `redis-cli ping`; API `GET /health/ready`;
worker `celery inspect ping`; beat checks that its schedule file is being rewritten.
`depends_on` waits for healthy databases and for the one-shot `migrate` job to finish.

## 4. Observability configuration

| What | How |
|---|---|
| Traces | `RAGOPTIMA_OTEL_ENABLED=true` + `RAGOPTIMA_OTEL_EXPORTER_OTLP_ENDPOINT`. Server spans per request (official FastAPI instrumentation) and a `job.run` span per attempt with `job_id`, `tenant_id`, `attempt` |
| Metrics | `ragoptima.jobs.submitted`, `.jobs.finished{status}`, `.jobs.retries`, `.jobs.recovered{to}`, `.trials.completed{state}`, `.job.duration` (s), `.http.requests{method,route,status}`, `.http.duration` (s), `.http.rate_limited`, `.auth.failures{status}` |
| Logs | `RAGOPTIMA_LOG_JSON=true` for JSON lines with `request_id`; PII/credentials redacted when `RAGOPTIMA_REDACT_PII=true` |
| Probes | liveness `/health/live`, readiness `/health/ready` (503 when not ready) |

Without an endpoint the OpenTelemetry API is a no-op, so tracing costs nothing when off.

## 5. Retention and privacy

All three knobs default to "keep forever". With values set, the Celery beat task (every 6 h),
`POST /api/admin/retention/run` and `ragoptima retention [--dry-run]` apply them:

- `job_retention_days`: delete *finished* jobs older than N days (running jobs never).
- `case_retention_days`: **scrub** (not delete) free text in `trial_cases.result_json` and
  `evaluations.cases_json` of older trials/evaluations: ids and numeric/boolean values stay so
  aggregates remain reproducible; every other string becomes `[scrubbed]`. Idempotent.
- `audit_retention_days`: delete old audit rows; the chain verifies from the oldest survivor.

Immutable rows are rewritten through Core SQL on purpose (the ORM guard blocks accidental
edits, retention is the one sanctioned exception). Custom PII handling: pass a `Redactor`
implementation to `Platform(..., redactor=...)` (see SECURITY.md).

## 6. RAG parameters (the thing being optimised)

From `ragoptima params` (13 parameters registered; the rest of the specification's catalogue is
declared unsupported by the simulated adapter):

| id | category | type | default | range / choices | re-index |
|---|---|---|---|---|---|
| `chunk_size` | document_processing | int | 1000 | 200-2000 step 100 | yes |
| `chunk_overlap` | document_processing | int | 100 | 0-300 step 25 | yes |
| `chunking_strategy` | document_processing | categorical | fixed | fixed, recursive, semantic | yes |
| `embedding_model` | embeddings | categorical | sim-embed-small | sim-embed-small, sim-embed-large | yes |
| `retrieval_strategy` | retrieval | categorical | dense | dense, sparse, hybrid, multi_query | no |
| `top_k` | retrieval | int | 5 | 1-20 | no |
| `bm25_weight` | retrieval | float | 0.5 | 0-1 step 0.05 (only active for `hybrid`) | no |
| `reranker_enabled` | reranking | bool | false | - | no |
| `reranker_candidate_pool` | reranking | int | 20 | 5-50 step 5 (only when reranking) | no |
| `temperature` | generation | float | 0.2 | 0-1 step 0.1 | no |
| `max_output_tokens` | generation | int | 256 | 64-1024 step 64 | no |
| `system_prompt_version` | generation | categorical | v1 | v1, v2, v3 | no |
| `abstention_threshold` | generation | float | 0.0 | 0-1 step 0.05 | no |

Cross-parameter constraints (e.g. `chunk_overlap < chunk_size`) are validated before any trial
is spent; `POST /api/configurations/validate` exposes the same check.

## See also

- Catalog endpoints for custom parameters, constraints, configuration versions, diff and import/export: [API.md](API.md). Registry export/import: `GET /api/configurations/registry/export`.
- Connector parameter mapping (`per_request` / `reindex` / `infrastructure`): [CONNECTORS.md](CONNECTORS.md).
- Frontend Configuration Studio (validate, save versions, history, diff, custom parameters): [FRONTEND.md](FRONTEND.md).
