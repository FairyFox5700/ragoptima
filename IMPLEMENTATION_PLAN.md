# RAGOptima implementation plan

Method: strict TDD in vertical slices. Each slice = one failing test -> minimal code -> green
-> refactor. Slices 1-16 below are **done** in this milestone; phases 6-7 are delivered on the
analytics branch (see "Phases 6-7"); the remaining phases are **not started**.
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

## Next phases (not started)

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
5. **Phase 6/7 - analytics.** **Delivered on branch `feat/optimization-analytics`** (see
   "Phases 6-7" below and `docs/ANALYTICS.md`). Still open: the multi-algorithm benchmark report
   (random vs TPE over repeated seeds) in `BENCHMARKS.md`, fANOVA/SHAP, plots.
6. **Evaluator reliability.** LLM-judge interface + versioned judge prompts, calibration
   datasets, human review, disagreement reports, known-bad-example regression tests.
7. **Phase 8 - frontend.** Next.js/TypeScript pages bound to the real API (no hardcoded charts).
8. **Phase 9 - hardening.** Alembic migrations + PostgreSQL CI, RBAC/tenancy, rate limiting,
   audit trail, OpenTelemetry, GitHub Actions, secrets handling, PII redaction.
9. **Phase 10 - portfolio.** Remaining guides (API, SECURITY, EVALUATION, CONNECTOR, ...),
   diagrams, screenshots, benchmark report.

## Phases 6-7 (this branch): optimizer hardening + analytics

| Slice (test file) | Delivered |
|---|---|
| `test_engine_edge_cases.py` | Strict trial lifecycle, partial/duplicate/invalid handling, failure circuit breaker, budget guarantees across restarts, resume refusal on algorithm/objective change, crash/unreadable-trial handling, grid + history restore |
| `test_service_resume.py` | Crash reconciliation, grid resume, single-use holdout across resumed studies (`holdout_consumed`), partial trial persistence |
| `test_prompt_optimizer.py` | Prompt-optimization seam; DSPy honestly unavailable; holdout structurally unreachable |
| `test_analytics_stats.py`, `landscapes.py` | numpy-only statistics (Spearman, ANOVA/F, Holm, bootstrap, permutation); guarded trial table |
| `test_analytics_importance.py`, `test_analytics_landscape.py` | Importance, sensitivity, correlation, interactions on known synthetic landscapes, with minimum-sample/confidence warnings |
| `test_experiments.py`, `test_regression_detector.py` | Paired bootstrap comparison (Holm, effect sizes); configurable regression detector incl. slices |
| `test_analytics_tradeoffs.py`, `test_recommendations.py` | Pareto trade-off explanations; grounded, non-causal recommendation engine |
| `test_analytics_persistence.py`, `test_service_analytics.py`, `test_api_analytics.py`, `test_cli.py` | Persistence/idempotence, REST endpoints, CLI `analyze`, and the no-holdout-feedback tests (poisoned holdout, zero adapter calls, unchanged audit counter) |

Process notes (honest): the analytics were built test-first against synthetic landscapes with
known truth, then exercised on the real simulated pipeline. Two checks that failed on first
contact were fixed in the *method*, not by loosening the claim: permutation p-values under Holm
correction lost power (categorical correlations now use an exact F-test), and metric x metric
trade-offs drowned in dozens of redundant metrics (default scope is now the study's objective
metrics). On the 30-trial demo study the engine finds almost nothing significant - that is the
correct, reported outcome at that sample size. Not done: fANOVA/SHAP, plots, benchmark report,
parallel trials, a real DSPy run.

## Definition of done for milestone 1

- [x] Optimization finds a configuration better than the baseline on real (simulated) experiments.
- [x] Winner validated once on an untouched holdout; verdict stated honestly.
- [x] Budgets and stopping criteria enforced; duplicates cached; failures recorded.
- [x] Results persisted (SQLite) and studies resumable after restart.
- [x] API, CLI, Dockerfile/compose, pinned dependencies, README commands.
- [ ] Docker image build/run **verified** - not verified here.
- [ ] PostgreSQL run **verified** - not verified here.
