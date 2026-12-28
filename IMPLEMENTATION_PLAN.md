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

## Phases 2-4 (branch `feat/connectors-datasets`): done, with caveats

Process note (honest): the registry slice (`test_registry_dynamic.py`) was written red-first. For
the connector, dataset and API slices the tests and code were developed in tight alternation and some
suites were written after the module they cover, then run and corrected; they were not all
red-first. The black-box connector is tested against a real local `http.server`, the extension
adapters against the real `langchain-core` / `llama-index-core` packages (skipped if not installed)
and with the packages masked.

| Phase | Delivered | Tests |
|---|---|---|
| 2 - connectors | strict declarative black-box spec, path language, SSRF egress policy + IP-pinned client, timeouts/retries/size limits, capability discovery + unsupported-parameter honesty, `AdapterRegistry`, optional LangChain/LlamaIndex adapters, application CRUD/validate/test-connection/capabilities/preview endpoints | `test_connector_paths_ssrf`, `test_connector_spec`, `test_blackbox_adapter`, `test_adapters_registry_extensions`, `test_api_applications` |
| 3 - configuration | dynamic parameters (custom CRUD, dependency/cycle checks, declarative constraints), capability/reindex-aware validation, snapshots with versions/diff/import/export, search-space CRUD + versions + analysis + import/export, registry import/export | `test_registry_dynamic`, `test_config_apis_core`, `test_api_configurations`, `test_api_search_spaces` |
| 4 - datasets | CRUD, CSV/JSON/JSONL import/export, immutable versions, duplicate, statistics, quality, auto-partitioning, exact/near/group leakage protection, holdout reveal audit | `test_dataset_domain`, `test_api_datasets` |
| evaluators | evaluator/metric metadata endpoints, generic baseline endpoints (train/validation only) | `test_api_evaluation` |
| persistence | ten catalog tables, Alembic-ready metadata boundary (no migrations), immutability guards | `test_catalog_persistence` |

Still open from these phases: encrypted secret storage, per-user audit identity, optimization runs
against registered applications/datasets (Phase 5), live-LLM verification of the LangChain/LlamaIndex
adapters, PostgreSQL verification and the Alembic migration scripts themselves.

## Next phases (not started)

Ordered by dependency and value; each stays test-first.

1. **Phase 5 - experiment engine.** Celery + Redis workers (or an in-process queue first),
   pause/resume/cancel endpoints, bounded parallelism (note: Optuna `constant_liar` for TPE),
   Optuna on PostgreSQL, restart recovery for in-flight trials.
2. **Phase 6/7 - analytics.** Parameter importance (Optuna fANOVA / permutation), sensitivity,
   correlations, recommendation engine grounded in trial data, multi-algorithm benchmark
   report (random vs TPE over repeated seeds) in `BENCHMARKS.md`.
3. **Evaluator reliability.** LLM-judge interface + versioned judge prompts, calibration
   datasets, human review, disagreement reports, known-bad-example regression tests.
4. **Phase 8 - frontend.** Next.js/TypeScript pages bound to the real API (no hardcoded charts).
5. **Phase 9 - hardening.** Alembic migrations + PostgreSQL CI, RBAC/tenancy, rate limiting,
   audit trail, OpenTelemetry, GitHub Actions, secrets handling, PII redaction.
6. **Phase 10 - portfolio.** Remaining guides (API, SECURITY, EVALUATION, CONNECTOR, ...),
   diagrams, screenshots, benchmark report.

## Definition of done for milestone 1

- [x] Optimization finds a configuration better than the baseline on real (simulated) experiments.
- [x] Winner validated once on an untouched holdout; verdict stated honestly.
- [x] Budgets and stopping criteria enforced; duplicates cached; failures recorded.
- [x] Results persisted (SQLite) and studies resumable after restart.
- [x] API, CLI, Dockerfile/compose, pinned dependencies, README commands.
- [ ] Docker image build/run **verified** - not verified here (nor re-verified for phases 2-4).
- [ ] PostgreSQL run **verified** - not verified here.
