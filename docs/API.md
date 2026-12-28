# API reference

Base URL `http://localhost:8000`, interactive OpenAPI at `/docs`. JSON in, JSON out. All demo
results are **SIMULATED** (see the `simulated` / `notice` fields).

## Conventions

| Topic | Behaviour |
|---|---|
| Errors | always `{"error": {"code": "<machine_code>", "message": "<human text>"}}`. Codes: `unauthorized` 401, `forbidden` 403, `not_found` 404, `validation_error` 422, `invalid_request` 400, `invalid_transition` 409, `idempotency_conflict` 409, `rate_limited` 429, `queue_full` 429, `export_refused` 403, `secrets_unavailable` 503, `application_unreachable` 502, `search_space_application_mismatch` 422, `read_only` 409 (built-in demo records), `in_use` 409, `internal_error` 500 |
| Auth | `X-API-Key: <key>` or `Authorization: Bearer <key>`. With `RAGOPTIMA_AUTH_MODE=disabled` (local default) every caller is an anonymous platform admin - never expose that mode to a network. Public: `/health*`, `/docs`, `/openapi.json` |
| Roles | `viewer` read · `operator` + run experiments · `approver` + export · `admin` + manage keys/connection settings/audit. Details in [SECURITY.md](SECURITY.md) |
| Tenancy | the tenant comes from the API key, never from a header. Other tenants' resources - studies, jobs, evaluations **and every catalog record** - answer **404**; list endpoints only return the caller's own records (plus the shared, read-only built-in demo records) |
| CORS | **off by default** (no `Access-Control-*` headers). `RAGOPTIMA_CORS_ALLOWED_ORIGINS` lists explicit origins (no wildcards); then preflights (`OPTIONS`) are answered without credentials, allowed origins get `Access-Control-Allow-Origin` (also on 401/403/429 so the UI can read the error) and the headers `Authorization, Content-Type, X-API-Key, Idempotency-Key, X-Request-ID` are allowed; `X-Request-ID` and the rate-limit headers are exposed. Credentials mode is opt-in (`RAGOPTIMA_CORS_ALLOW_CREDENTIALS`) |
| Rate limit | every response carries `X-RateLimit-Limit` / `X-RateLimit-Remaining`; over the limit: `429` + `Retry-After`. `/health*` exempt |
| Correlation | send `X-Request-ID` (echoed) or one is generated; it appears in logs and audit events |
| Pagination | `limit` (1-200/500) + `offset`; list responses are `{"total","limit","offset","items"}` |

## Health

| | |
|---|---|
| `GET /health/live` | process is up. `{"status":"alive","version":"0.1.0"}` |
| `GET /health/ready` | **200** when the database answers, the Alembic revision is at head (or the DB is an unmanaged SQLite file), and - for `execution_backend=celery` - the broker answers PING. **503** otherwise |
| `GET /health` | legacy milestone-1 endpoint (database, adapter health, `simulated`) |

```json
{"status":"ready","checks":{"database":"ok","schema":"ok (0003)","broker":"ok","execution_backend":"celery"},"version":"0.1.0"}
```

## Background jobs (Celery/Redis, thread pool or inline)

A *job* runs one optimization study asynchronously. The job row in the database is the single
source of truth for status; brokers only deliver job ids.

```mermaid
stateDiagram-v2
    [*] --> queued: POST /api/jobs/optimization
    queued --> running: worker claims (atomic, limits enforced)
    running --> succeeded
    running --> failed: permanent error / attempts exhausted
    running --> queued: transient error (retry with backoff)<br/>or lease expired (recovery)
    running --> paused: pause honoured after the current trial
    running --> cancelled: cancel honoured after the current trial
    queued --> paused: pause
    paused --> queued: resume
    queued --> cancelled: cancel
    paused --> cancelled: cancel
    succeeded --> [*]
    failed --> [*]
    cancelled --> [*]
```

| Endpoint | Permission | Notes |
|---|---|---|
| `POST /api/jobs/optimization` | run | body below; header `Idempotency-Key` (1-128 chars). **202** + job (new, queued/running), **200** if it already existed or already finished (inline) |
| `GET /api/jobs?status=&limit=&offset=` | read | own tenant only, newest first |
| `GET /api/jobs/{id}` | read | status, `display_status` (`pausing`/`cancelling` while a request is pending), `progress`, `attempt`, `error`, `result`, `links` |
| `POST /api/jobs/{id}/pause` | run | cooperative: stops after the current trial. **409** for `grid` (no checkpoint) |
| `POST /api/jobs/{id}/resume` | run | paused → queued (resets the retry budget); withdraws a not-yet-honoured pause |
| `POST /api/jobs/{id}/cancel` | run | queued/paused: immediate; running: after the current trial. Idempotent |

Request (`extra` fields are rejected):

```json
{"name": "nightly", "algorithm": "tpe", "mode": "quality_first", "max_trials": 12, "seed": 0,
 "search_space": "demo", "max_seconds": null, "max_cost": null, "patience": null,
 "top_n_for_validation": 3, "max_consecutive_failures": null, "regression_config": null,
 "application_id": null, "dataset_id": null, "dataset_version": null,
 "search_space_id": null, "search_space_version": null}
```

`algorithm`: `random | grid | tpe | nsga2` · `mode`: `quality_first | cost_efficiency | balanced`
(or a full `objectives` object, required for `nsga2`) · `search_space`: `"demo"` or a
`SearchSpace` object · `max_trials` ≤ 5000. At least one hard budget is always applied.

**Study targets (optional ids).** Leave `application_id`, `dataset_id`/`dataset_version` and
`search_space_id`/`search_space_version` out and the study runs against the built-in simulated
legal RAG, its demo dataset and `search_space` - exactly as before. Name any of them and the study
runs against *your tenant's* registered application, imported dataset version and saved search
space (unnamed parts default to the demo's; a version needs its id; `search_space_id` together with
an inline `search_space` is a `400`). A job pins the versions at submit time (the stored spec shows
them); an id of another tenant or a missing record is `404` at submit. Before the first trial
the application's real capabilities are checked - unsupported parameters, a base configuration it
rejects, a dataset without train/validation/holdout cases, an unreachable application
(`502 application_unreachable`) and a failing baseline are refused/failed up front; see
[OPTIMIZATION_GUIDE.md](OPTIMIZATION_GUIDE.md#optimizing-a-registered-application). Such studies
report `simulated: false` and record what they ran against in `spec.resolved`.

Real response (thread backend, trimmed):

```json
{"id": "55045491-e7fe-442d-b19f-09456f98843b", "tenant_id": "acme", "kind": "optimization",
 "status": "queued", "display_status": "queued", "control": "none", "study_id": null,
 "attempt": 0, "max_attempts": 3, "progress": {}, "result": null, "error": null,
 "idempotency_key": "nightly-2026-12-27", "created": true,
 "links": {"self": "/api/jobs/55045491-e7fe-442d-b19f-09456f98843b"}}
```

After a few seconds (`links` gain `study`, `trials`, `report`):

```json
{"status": "paused", "attempt": 1,
 "progress": {"trials_this_attempt": 4, "last_trial": 3, "last_state": "complete",
              "best_score_this_attempt": 0.8423398080285741}}
```

and when finished:

```json
{"status": "succeeded", "result": {"study_id": "67d80ce4-…", "status": "completed",
  "stop_reason": "max_trials", "n_trials": 12, "baseline_score": 0.6253,
  "best_score": 0.8557, "holdout_improvement": 0.1594, "selected_on": "validation",
  "simulated": true}}
```

Semantics worth knowing:

- **Idempotency.** Same `Idempotency-Key` + same body → the original job, nothing re-enqueued
  (`"created": false`). Same key + different body → `409 idempotency_conflict`. Keys are scoped
  per tenant. Without a key every call is a new job.
- **Bounded concurrency.** `RAGOPTIMA_MAX_CONCURRENT_JOBS` (global) and
  `…_PER_TENANT` are enforced atomically when a worker claims a job; a job over the limit stays
  `queued` and is redelivered. `RAGOPTIMA_MAX_QUEUED_JOBS_PER_TENANT` bounds the queue
  (`429 queue_full`).
- **Retries.** Transient errors re-queue with exponential backoff up to `max_attempts`;
  `ValueError`/validation errors fail immediately. The retried attempt *resumes the same study*
  from its checkpoint; completed trials are never re-run.
- **Crash recovery.** A worker heart-beats its lease; if it stops, the next `recover` pass
  (Celery beat every 60 s, or `POST /api/admin/jobs/recover`, or `ragoptima jobs recover`)
  re-queues the job, honouring a pending pause/cancel and the attempt budget. A study whose
  holdout was already evaluated is **never** re-finalised; the job fails with an explanation.
- **Graceful shutdown.** On SIGTERM (thread backend `shutdown`, Celery warm shutdown → the
  parent signals pool children) a running job stops after its current trial, its study is
  marked `paused`/`interrupted`, the job returns to `queued` with the attempt refunded, and
  Celery re-publishes it (thread/inline: restart recovery re-dispatches queued jobs). SIGKILL
  skips all of this and is covered by lease-based recovery instead.
- **Grid search** keeps no state, so it cannot be paused and a retried grid job starts a fresh
  study (the partial one is marked `superseded`).

## Studies, evaluations, reports (milestone-1 endpoints, now RBAC- and tenant-aware)

| Endpoint | Permission |
|---|---|
| `GET /api/application/capabilities` | read |
| `GET /api/configurations/parameters` · `POST /api/configurations/validate` | read · run |
| `GET /api/datasets/demo/statistics` | read |
| `POST /api/evaluations/baseline` | run |
| `GET /api/evaluations?kind=&study_id=` · `GET /api/evaluations/{id}` | read (list is filtered to the caller's tenant) |
| `POST /api/optimization/start` | run - **synchronous**, ≤ 200 trials; the local fallback. Prefer `/api/jobs/optimization`. Accepts the same optional target ids as the job request |
| `GET /api/optimization?status=&algorithm=&q=&sort=&order=&limit=&offset=` | read - **the caller's own studies**, newest first (`sort`: `created_at\|updated_at\|name\|status`, `limit` ≤ 200). A platform admin sees every tenant's studies (items carry `tenant_id`). Items: `id, name, algorithm, status, stop_reason, simulated, tenant_id, created_at, updated_at, n_trials, application_id, dataset_id, dataset_version, search_space_id, baseline_score, winner_validation_score, holdout_improvement, verdict, links` - no trials, spec or per-case data |
| `GET /api/optimization/{id}` · `/trials` · `/best-trials` · `/pareto-frontier` · `/comparison` | read |
| `GET /api/reports/{id}` | read |
| `POST /api/optimization/{id}/export` | **approve**; needs `approved_by` and a holdout evaluation; returns the config, applies nothing |

`/trials` supports `limit`, `offset`, `sort` (`number|score|cost|created_at`), `order`,
`state` (`complete|failed`).

## Administration

| Endpoint | Permission | |
|---|---|---|
| `POST /api/admin/api-keys` | manage | `{"name","role","tenant_id?","ttl_days?"}` → **201** with the key shown once. Only a platform admin may set another tenant |
| `GET /api/admin/api-keys` | manage | own tenant; never returns key material |
| `DELETE /api/admin/api-keys/{id}` | manage | revoke |
| `PUT /api/connection-settings/{name}` | manage | `{"kind","config":{…},"secrets":{…}}`; secrets are Fernet-encrypted, responses list only `secret_keys` |
| `GET /api/connection-settings[/{name}]` · `DELETE …/{name}` | manage | tenant-scoped |
| `GET /api/audit/events?action=&actor=&resource_id=&tenant_id=` | manage | newest first; `tenant_id` of another tenant needs a platform admin |
| `GET /api/audit/verify?tenant_id=` | manage | `{"ok": true, "events_checked": 2, …}` - recomputes the hash chain |
| `POST /api/admin/jobs/recover` | platform admin | `{"requeued","failed","paused","cancelled","redispatched"}` |
| `POST /api/admin/retention/run` | platform admin | `{"dry_run": true}` (default) previews the configured retention policy |

Example audit event (secret *values* never appear; `secret_field_names` is metadata):

```json
{"seq": 2, "actor": "bootstrap-admin", "role": "admin", "action": "connection_settings.put",
 "resource_type": "connection_settings", "resource_id": "prod-rag", "outcome": "success",
 "request_id": "e92b1acb…", "ip": "127.0.0.1",
 "details": {"kind": "http", "secret_field_names": ["api_key"]}, "hash": "0a5b23da…"}
```

Generic audit rules: every denied request (401/403/429) and every successful mutation outside
`/api/jobs`, `/api/admin`, `/api/connection-settings` is recorded as `http.<METHOD> <route>`;
job lifecycle events (`job.submit|pause|resume|cancel|retry|recovered|succeeded|failed|cancelled`,
the latter by `system:worker`), key and connection-settings changes are recorded explicitly.

## Catalog, connectors, datasets, evaluators and analytics

These routers sit behind the same guard as everything else: reads need `viewer`, any mutation
needs at least `operator` (`run`). Interactive details for every route are in OpenAPI (`/docs`).

| Area | Endpoints | Guide |
|---|---|---|
| Applications / connectors | `GET /api/connectors/types`, `POST /api/connectors/validate`, `/api/applications` CRUD, `POST /api/applications/{id}/test-connection`, `GET …/capabilities?live=`, `POST …/preview-request`, `GET …/baseline` | [CONNECTORS.md](CONNECTORS.md) |
| Configurations | `GET\|POST /api/configurations/parameters` (custom parameters), `/constraints`, `/registry/export\|import`, `POST /api/configurations/validate`, `/api/configurations` (create/list/get/patch), `…/versions`, `…/history`, `…/diff/{other}`, `import`, `export` | [CONFIGURATION_GUIDE.md](CONFIGURATION_GUIDE.md) |
| Search spaces | `/api/search-spaces` CRUD, `validate`, `import`, `…/versions`, `…/export` | [OPTIMIZATION_GUIDE.md](OPTIMIZATION_GUIDE.md) |
| Datasets | `/api/datasets` CRUD, `import`, `…/versions`, `…/duplicate`, `…/cases`, `…/statistics`, `…/quality`, `…/export` | [DATASETS.md](DATASETS.md) |
| Evaluators / baselines | `GET /api/evaluators[/{id}]`, `GET /api/metrics[/{name}]`, `POST\|GET /api/baselines`, `GET /api/audit` (catalog audit, `manage`) | [EVALUATION_GUIDE.md](EVALUATION_GUIDE.md) |
| Analytics | `GET /api/optimization/{id}/parameter-importance\|sensitivity\|correlations\|interactions\|tradeoffs\|recommendations\|analyses`, `GET /api/analyses/{id}`, `POST\|GET /api/reports/{id}/analytics`, `POST\|GET /api/comparisons[/{id}]`, `GET /api/prompt-optimizers`, `POST /api/prompt-optimizers/select` | [ANALYTICS.md](ANALYTICS.md) |

Tenancy: study, evaluation, job, analysis and comparison ids are tenant-checked (foreign ids
answer 404; comparison bodies naming a foreign evaluation answer 404; `GET /api/comparisons` lists
only the caller's). **Applications, datasets, configurations, search spaces, custom
parameters/constraints, baselines and the catalog audit are tenant-scoped too**: a record belongs
to the tenant whose key created it; names are unique per tenant; reading or changing another
tenant's record answers 404; every list contains only the caller's records. The built-in demo
application, demo dataset and `demo-legal-rag` search space are visible to everybody and
read-only (`409 read_only` on change). A configuration created for a study (winner, baseline)
belongs to the study's tenant; `GET /api/configurations` lists the configurations registered
through the catalog (configuration API, baselines) - a study's internal trial snapshots are
reachable by id only. Custom parameters/constraints change only the creating tenant's registry.
A platform admin has no cross-tenant access to catalog records. See [SECURITY.md](SECURITY.md) §4.

Connector credentials: an application's `auth.secret_ref` is `env:NAME` (server environment,
never the platform's own `RAGOPTIMA_*` variables) or `conn:NAME#KEY` (a field of the same tenant's
encrypted connection settings `NAME`, see [CONNECTORS.md](CONNECTORS.md)); plaintext is never
returned by any endpoint.

## Not in this API (yet)

- Server-sent events / WebSocket progress streaming (poll `GET /api/jobs/{id}`; the `progress`
  field updates after every trial), PDF reports, SSO/OIDC.
- Per-tenant egress allow-lists (one server-wide connector egress policy) and cross-tenant
  catalog administration.
