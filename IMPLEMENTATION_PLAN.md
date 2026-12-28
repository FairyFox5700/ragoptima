# RAGOptima implementation plan

Method: strict TDD in vertical slices. Each slice = one failing test -> minimal code -> green
-> refactor. Slices 1-16 below are **done** in this milestone; later phases are **not started**.
Phase numbers follow the master prompt (section 26).

## Milestone 1 (this change set): backend optimization tracer bullet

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

## Platform/infra track (phases 5, 9, 10 - infrastructure portions): DONE on `feat/platform-infra`

| Item | Delivered | Evidence |
|---|---|---|
| Phase 5 orchestration | Celery + Redis backend, thread and inline fallbacks; idempotent jobs; bounded global/per-tenant concurrency; retries with backoff; pause/resume/cancel; per-trial checkpoint; lease-based crash recovery; status APIs | `test_orchestration*.py`, `test_celery_integration.py` (real Redis), `test_full_stack_e2e.py` (SIGKILL) |
| Phase 9 persistence | Alembic migrations (SQLite + PostgreSQL 16), psycopg 3 driver, drift guard | `test_migrations.py`, `test_integration_postgres.py` (real PG16) |
| Phase 9 security | API keys, RBAC, tenant isolation, rate limiting (local + Redis), Fernet-encrypted connection settings, hash-chained audit trail, PII redaction + retention seams | `test_security.py`, `test_platform_api.py` |
| Phase 9 observability | OpenTelemetry traces + metrics, structured logs, `/health/live`, `/health/ready` | `test_platform_api.py`, `test_platform_misc.py` |
| Phase 9 CI/infra | Compose (api, worker, beat, postgres, redis, migrate; profiles, health checks), GitHub Actions (lint, mypy, tests+coverage, migrations on PG, stack smoke, docker, frontend hook, pip-audit, bandit, Trivy, gitleaks, CodeQL), Dependabot | `test_compose.py`, `actionlint`, `scripts/smoke_stack.py` |
| Phase 10 docs | DEVELOPMENT, API, CONFIGURATION_GUIDE, OPTIMIZATION_GUIDE, EVALUATION_GUIDE, CONNECTOR_GUIDE, SECURITY, BENCHMARKS, DEMO + Mermaid diagrams | `docs/` |

Still open from this track: build/run the Docker image on a real daemon; run the OTLP exporter
against a real collector; SSO/OIDC; database row-level security; SSE/WebSocket progress
streaming; parallel trials inside one study; Alembic revisions for tables added by the sibling
branches (the drift test will force this at merge time).

## Next phases (not started; items 4 and 8 are now covered by the section above)

Ordered by dependency and value; each stays test-first.

1. **Phase 2 - connector framework.** Black-box HTTP adapter (request/response mapping,
   timeouts, retries, SSRF guard with allow-list, credential encryption), connection testing
   endpoints, LangChain and LlamaIndex adapters as optional extras.
2. **Phase 3 - configuration/search-space APIs.** CRUD + versioning endpoints, import/export,
   remaining registry parameters, search-space persistence.
3. **Phase 4 - datasets.** CSV/JSON/JSONL import, edit/tag/duplicate/version, stratified
   auto-partitioning with leakage check on import.
4. **Phase 5 - experiment engine.** Celery + Redis workers (or an in-process queue first),
   pause/resume/cancel endpoints, bounded parallelism (note: Optuna `constant_liar` for TPE),
   Optuna on PostgreSQL, restart recovery for in-flight trials.
5. **Phase 6/7 - analytics.** Parameter importance (Optuna fANOVA / permutation), sensitivity,
   correlations, recommendation engine grounded in trial data, multi-algorithm benchmark
   report (random vs TPE over repeated seeds) in `BENCHMARKS.md`.
6. **Evaluator reliability.** LLM-judge interface + versioned judge prompts, calibration
   datasets, human review, disagreement reports, known-bad-example regression tests.
7. **Phase 8 - frontend.** Next.js/TypeScript pages bound to the real API (no hardcoded charts).
8. **Phase 9 - hardening.** Alembic migrations + PostgreSQL CI, RBAC/tenancy, rate limiting,
   audit trail, OpenTelemetry, GitHub Actions, secrets handling, PII redaction.
9. **Phase 10 - portfolio.** Remaining guides (API, SECURITY, EVALUATION, CONNECTOR, ...),
   diagrams, screenshots, benchmark report.

## Definition of done for milestone 1

- [x] Optimization finds a configuration better than the baseline on real (simulated) experiments.
- [x] Winner validated once on an untouched holdout; verdict stated honestly.
- [x] Budgets and stopping criteria enforced; duplicates cached; failures recorded.
- [x] Results persisted (SQLite) and studies resumable after restart.
- [x] API, CLI, Dockerfile/compose, pinned dependencies, README commands.
- [ ] Docker image build/run **verified** - not verified here.
- [x] PostgreSQL run **verified** (platform track): migrations, job claims, audit chain and full
      studies against a real PostgreSQL 16 (`pgserver`), see `tests/test_integration_postgres.py`.
