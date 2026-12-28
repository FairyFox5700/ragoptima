# RAGOptima implementation plan and status

Method: strict TDD in vertical slices (one failing test -> minimal code -> green -> refactor), with
the honest exceptions noted below. Phase numbers follow the master prompt (section 26).
`main` now contains the optimization core plus four merged tracks; this file records what each
delivered, the evidence, and what is still open.

## Status at a glance

| Phase / track | Status | Main evidence |
|---|---|---|
| Milestone 1 - optimization core (slices 1-16) | done | `test_metrics`, `test_config`, `test_engines`, `test_service`, `test_api`, `test_cli`, ... |
| Phase 2 - connector framework (black-box HTTP, SSRF guard, LangChain/LlamaIndex extras) | done; extras and real services not live-tested | `test_connector_spec`, `test_connector_paths_ssrf`, `test_blackbox_adapter`, `test_adapters_registry_extensions`, `test_api_applications` |
| Phase 3 - configuration / search-space APIs | done | `test_config_apis_core`, `test_registry_dynamic`, `test_api_configurations`, `test_api_search_spaces` |
| Phase 4 - datasets | done | `test_dataset_domain`, `test_api_datasets` |
| Evaluator catalog and baselines (API) | done; LLM-judge calibration not built | `test_api_evaluation`, `test_catalog_persistence`, `test_cost_unknown` |
| Phase 5 - experiment orchestration | done | `test_orchestration*`, `test_celery_integration` (real Redis), `test_full_stack_e2e` (SIGKILL) |
| Phases 6-7 - analytics, recommendations, prompt seam | done; analytics on SQLite only | `test_analytics_*`, `test_recommendations`, `test_regression_detector`, `test_prompt_optimizer`, `test_engine_edge_cases`, `test_service_resume`, `test_api_analytics` |
| Phase 8 - frontend (11 screens) | built and unit-tested; wired to milestone-1 endpoints only | `frontend/` Vitest (117 tests), Playwright (mocked) |
| Phase 9 - persistence, security, observability, CI | done | `test_migrations`, `test_integration_postgres` (real PG16), `test_security`, `test_platform_api`, `test_compose` |
| Phase 10 - docs | done, refreshed in the integration pass | `README.md`, `ARCHITECTURE.md`, `docs/` |
| **Integration QA (this pass)** | done | `test_integration_all_domains.py`, migration drift check, contract check of the UI against the merged backend |

## Milestone 1: backend optimization tracer bullet

| # | Slice (test file) | Delivered |
|---|---|---|
| 1 | `test_metrics.py` | Recall/Precision@K, MRR, NDCG, hit rate, context precision/recall, percentiles |
| 2 | `test_config.py` | Registry, validation, constraints, dependency normalisation, immutable hashed snapshots, JSON/YAML |
| 3 | `test_datasets.py` | Test cases, content-hashed immutable versions, partition isolation, quality report |
| 4 | `test_synthetic_corpus.py`, `test_synthetic_adapter.py` | Deterministic 145-case corpus; `RAGAdapter` contract; simulated pipeline |
| 5 | `test_evaluation.py` | Evaluators, claim-level hallucination, citation, cost, latency, aggregation |
| 6 | `test_budget.py` | Hard budgets, cost projection, patience, target, cancel, restore |
| 7 | `test_objectives.py` | Normalisation, constraints, 3 optimization modes |
| 8 | `test_search_space.py` | Ranges, grid enumeration + explosion guard, Pareto utilities |
| 9 | `test_engines.py` | Random / Grid / TPE / NSGA-II behind one interface; persistence + resume |
| 10 | `test_runner.py` | Retries, partial failure, per-run cost cap |
| 11 | `test_persistence.py` | SQLAlchemy models, repository, immutability guards |
| 12 | `test_comparison.py` | Paired bootstrap CIs, config diff, regression detection |
| 13 | `test_service.py` | Full loop, holdout-leakage tests, cost cap, resume, failures, export gate |
| 14 | `test_api.py` | FastAPI endpoints, auth, pagination, restart persistence |
| 15 | `test_cli.py` | Demo CLI, honest exit codes |
| 16 | `test_verdict.py` | No-overclaim verdicts wired into report and CLI |
| - | `test_landscape.py` | Characterisation of the simulated trade-offs (written after the pipeline, not red-first) |

Process notes (honest): the synthetic pipeline's internals (`synthetic/pipeline.py`) were
written together with `test_synthetic_adapter.py` (adapter-level behaviour tests were red first;
the pipeline algorithms themselves are exercised through them and through `test_landscape.py`,
which was written afterwards). Two assumed landscape effects failed when measured and were
documented as limitations rather than tuned until they passed.

## Connectors, configuration, datasets and evaluators (phases 2-4)

| Item | Delivered |
|---|---|
| Black-box HTTP connector | Declarative spec (request template, response/path mapping, parameter modes `per_request`/`reindex`/`infrastructure`, auth, timeouts, retries, limits), save-time validation, connection test (staged), request preview with masked credentials, capability discovery that can only narrow the declared set |
| SSRF / egress policy | Server-level settings (https-only, private/loopback/link-local/metadata blocked, host and port allow-lists), resolve-then-connect to the validated IP, no redirects/proxies/compression, size and time limits, secret scrubbing, `env:NAME` secrets only |
| Framework adapters | Adapter registry; optional LangChain and LlamaIndex adapters from operator-registered factories |
| Configuration APIs | Custom parameters and constraints, immutable configuration versions with history/diff, registry and configuration import/export, validation |
| Search-space APIs | CRUD, versions, validation against an application's capabilities, import/export, grid-size analysis |
| Datasets | Immutable numbered versions, CSV/JSON/JSONL import with per-row errors, formula-injection-safe export, stratified partitioning, exact/near-duplicate/group leakage checks, statistics and quality report, audited holdout reveal |
| Evaluator catalog | Evaluator and metric metadata endpoints, baselines on train/validation (never holdout), unknown token usage -> undefined cost |

Delivered in the backend-integration pass: studies and jobs can target registered applications,
imported dataset versions and saved search-space versions (explicit optional ids; capability
and configuration validation before any trial); connectors read the tenant's encrypted
connection settings (`conn:NAME#KEY`; `env:NAME` kept). Open: per-tenant egress allow-lists; evaluator reliability (judge calibration, human review, disagreement reports);
the remaining ~27 registry parameters of the original spec.

## Analytics (phases 6-7)

| Item | Delivered |
|---|---|
| Engine hardening | Strict trial-state errors, partial-result handling, circuit breaker, resume edge cases (budget across restarts, crash reconciliation) |
| Analytics | Importance (variance + permutation), sensitivity, correlations, interactions, trade-off explanations, recommendations grounded in trial ids; train-only, deterministic, stored in `analysis_results` |
| Comparison / regression | Paired bootstrap with Holm correction, configurable regression rules, stored in `comparisons` |
| Prompt seam | `versioned_selector` (train/validation only); DSPy is a seam only |
| Interfaces | REST endpoints (docs/API.md), `ragoptima analyze` CLI |

Open: DSPy integration; PostgreSQL run of the analytics endpoints; a multi-algorithm
(random vs TPE over repeated seeds) quality benchmark (`docs/BENCHMARKS.md` lists it as not measured).

## Platform/infra (phases 5, 9, 10 infrastructure portions)

| Item | Delivered | Evidence |
|---|---|---|
| Phase 5 orchestration | Celery + Redis backend, thread and inline fallbacks; idempotent jobs; bounded global/per-tenant concurrency; retries with backoff; pause/resume/cancel; per-trial checkpoint; lease-based crash recovery; status APIs | `test_orchestration*.py`, `test_celery_integration.py` (real Redis), `test_full_stack_e2e.py` (SIGKILL) |
| Phase 9 persistence | Alembic migrations 0001-0004 (SQLite + PostgreSQL 16; 24 tables; 0003 frozen explicit DDL, 0004 catalog tenancy), psycopg 3 driver, drift guard | `test_migrations.py`, `test_integration_postgres.py` (real PG16) |
| Phase 9 security | API keys, RBAC, tenant isolation (studies, evaluations, jobs, analyses, comparisons), rate limiting (local + Redis), Fernet-encrypted connection settings, hash-chained audit trail, PII redaction + retention seams | `test_security.py`, `test_platform_api.py`, `test_integration_all_domains.py` |
| Phase 9 observability | OpenTelemetry traces + metrics, structured logs, `/health/live`, `/health/ready` | `test_platform_api.py`, `test_platform_misc.py` |
| Phase 9 CI/infra | Compose (api, worker, beat, postgres, redis, migrate; profiles, health checks), GitHub Actions (lint, mypy, migrations on PG, tests+coverage, stack smoke, docker, frontend lint/typecheck/test/build/audit, pip-audit, bandit, Trivy, gitleaks, CodeQL), Dependabot | `test_compose.py`, `scripts/smoke_stack.py` |
| Phase 10 docs | Guides in `docs/` (see README) + Mermaid diagrams | `docs/` |

Open: build/run the Docker image on a real daemon (the CI `docker` job is the first real test);
run the OTLP exporter against a real collector; SSO/OIDC; database row-level security;
SSE/WebSocket progress streaming; parallel trials inside one study; per-tenant egress
allow-lists. (Tenant-scoped catalog records and the frozen `0003` landed in the backend
integration pass below.)

## Frontend (phase 8)

Next.js 16 app with all 11 screens (Overview, Applications, Configuration Studio, Dataset Studio,
Experiment Builder, Live Optimization, Experiment Explorer, Comparison Studio, Parameter Insights,
Recommendations, Reports), typed API client with Zod validation, demo mode, CSP, accessibility
checks, Vitest unit tests and Playwright e2e (mocked backend; a live-backend config exists).

Open (largest remaining gap): wire the screens to the endpoints that landed afterwards -
applications/connectors, datasets, configuration versions, search spaces, jobs with
pause/resume/cancel, analytics and recommendations, comparisons, metric catalog - and re-run the
live e2e against the merged backend. The backend now offers optional CORS
(`RAGOPTIMA_CORS_ALLOWED_ORIGINS`) and `GET /api/optimization` (tenant-scoped list of studies);
still open: wiring the UI to them, progress streaming, dark theme, a frontend Docker image,
Playwright in CI.
See [docs/FRONTEND.md](docs/FRONTEND.md).

## Backend integration pass: registered targets, catalog tenancy, secrets, CORS

TDD in vertical slices (tests in `tests/test_registered_targets.py`, `test_catalog_tenancy.py`,
`test_connection_secrets.py`, `test_cors.py`, `test_list_studies.py`, `test_migrations.py`,
`test_integration_postgres.py`). Mutation check: with the tenant filters of
`CatalogRepository` disabled, 8 of the tenancy tests fail (so they do detect a leak).

| Gap | Delivered |
|---|---|
| Studies/jobs only on the demo | Optional ids `application_id`, `dataset_id`/`dataset_version`, `search_space_id`/`search_space_version` on `POST /api/optimization/start` and `POST /api/jobs/optimization`; demo defaults unchanged when omitted. Resolution through the caller's tenant catalog; versions pinned at job submit; workers resolve per job tenant |
| Honest capability handling | Search-space parameters the application does not support (or that need infrastructure changes) are refused with the reason before any query; base configuration validated by the adapter; dataset needs train/validation/holdout; saved space must match the application; re-index caveats recorded as study warnings; unreachable application -> 502; failed baseline fails the study before any trial; `max_cost`-only budget refused when cost is undefined |
| Partition protocol on registered data | Unchanged service logic: optimizer feedback on train, validation selects, holdout evaluated once (winner + baseline) - verified on the wire against a local HTTP server |
| Secrets | `conn:NAME#KEY` resolved from the tenant's own encrypted connection settings; `env:NAME` kept, platform `RAGOPTIMA_*` variables never resolvable, optional allow-list; no plaintext in responses, previews, test results, audit or errors |
| Studies list | `GET /api/optimization` (tenant-scoped, filters, sort, pagination; platform admin sees all) |
| CORS | Off by default; explicit origins only (wildcards rejected at startup); credentials opt-in |
| Catalog tenancy | `tenant_id` + per-tenant names for applications, datasets, search spaces, configuration metadata, custom parameters/constraints, catalog audit; baselines/evaluations via ownership rows; built-in demo records shared and read-only; study ownership registered at creation (also for failed sync studies) |
| Migrations | `0003` frozen to explicit DDL (a test forbids ORM imports); `0004` adds tenancy with backfill; verified on SQLite and PostgreSQL 16 |

Also: `JobRequest` gained `max_consecutive_failures` and `regression_config`; analytics resolve the
registry recorded in the study (registered applications own their parameter set).

Open after this pass: UI wiring; per-tenant egress allow-lists; Celery workers have no
LangChain/LlamaIndex factories; registered-target studies were exercised against a local fake
HTTP service only; the full backend suite was again not run (30+ minutes).

## Integration QA pass (previous change set)

Found and fixed: cross-tenant read of `/api/analyses/{id}` and `/api/comparisons/{id}` (and
comparison creation/listing across tenants); the frontend's parameter schema rejecting the merged
backend's paginated `/api/configurations/parameters`; "Not yet supported" reasons that claimed the
backend lacked endpoints it now has; `frontend/.env.example` defaulting to a direct URL that would
fail on missing CORS; the Docker build context including `frontend/`; the CI frontend job being a
"skip if absent" stub. Verified: ruff, mypy --strict, migration chain and drift (SQLite and real
PostgreSQL 16), a representative backend slice, the new cross-domain integration test, frontend
lint/typecheck/unit/build, and a CLI demo + analyze smoke. **Not run:** the full backend suite
(30+ minutes), Playwright (mocked or live), Docker.

## Definition of done for milestone 1

- [x] Optimization finds a configuration better than the baseline on real (simulated) experiments.
- [x] Winner validated once on an untouched holdout; verdict stated honestly.
- [x] Budgets and stopping criteria enforced; duplicates cached; failures recorded.
- [x] Results persisted (SQLite) and studies resumable after restart.
- [x] API, CLI, Dockerfile/compose, pinned dependencies, README commands.
- [ ] Docker image build/run **verified** - not verified here.
- [x] PostgreSQL run **verified** (platform track): migrations, job claims, audit chain and full
      studies against a real PostgreSQL 16 (`pgserver`), see `tests/test_integration_postgres.py`.
