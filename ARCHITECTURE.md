# RAGOptima architecture (milestone 1: backend tracer bullet + phases 6-7 analytics)

Status legend: **[done]** implemented and tested · **[stub]** interface only · **[todo]** not built.
Everything below the "Not built" section is explicitly absent; nothing is faked.

## 1. What this milestone proves

Given a RAG application (behind a `RAGAdapter`), an evaluation dataset and a search space,
RAGOptima runs real experiments, learns from them (Optuna TPE / NSGA-II), and finds a
configuration that beats the baseline, then validates it once on an untouched holdout set.
The only application shipped is a **deterministic simulated legal RAG** - every number it
produces (retrieval, "LLM" answers, latency, cost) is simulated and labelled as such. No
paid API is used anywhere.

## 2. Component map

```mermaid
flowchart TD
    CLI["CLI<br/>(ragoptima)"]
    API["FastAPI<br/>(ragoptima.api.app)"]
    SVC["OptimizationService<br/>(ragoptima.service)"]

    CLI --> SVC
    API --> SVC

    SVC -->|baseline / trials| Runner["ExperimentRunner<br/>retries, cost cap"]
    SVC -->|search| Engine["OptimizationEngine (interface)<br/>Random · Grid · TPE · NSGA-II"]
    SVC -->|validation / holdout / report / export| Analytics["Analytics<br/>comparison · regressions · verdict · pareto"]

    Runner --> Adapter["RAGAdapter<br/>(interface)"]
    Engine --> OptStore[("Optuna storage<br/>(SQLite)")]
    Engine --> Budget["BudgetTracker<br/>(hard stops)"]
    Engine --> Objectives["ObjectiveSet<br/>normalization, constraints, 3 presets"]
    Engine --> SearchSpace["SearchSpace<br/>(over ConfigurationRegistry)"]

    Adapter --> Synthetic["SyntheticRAGAdapter"]
    Adapter -.-> Future["[todo] black-box HTTP ·<br/>LangChain · LlamaIndex adapters"]
    Synthetic --> Pipeline["synthetic.pipeline<br/>chunking · BM25 · pseudo-dense · rerank · rule-based generator"]

    subgraph Supporting["Supporting modules"]
        Evaluators["EvaluatorRegistry<br/>retrieval · answer · hallucination · citation · cost · latency"]
        Registry["ConfigurationRegistry + ConfigSnapshot<br/>immutable, hashed, JSON/YAML"]
        Dataset["Dataset model<br/>TestCase · DatasetVersion (content-hashed) · PartitionedDataset"]
        Persistence[("Persistence<br/>SQLAlchemy 2 models + Repository<br/>SQLite local → PostgreSQL target")]
    end

    Runner --> Evaluators
    SearchSpace --> Registry
    SVC --> Dataset
    SVC --> Persistence

    classDef todo fill:#f5f5f5,stroke:#999,stroke-dasharray: 4 3,color:#777;
    class Future todo;
```

### Package layout (`src/ragoptima/`)

| Package / module | Responsibility | Status |
|---|---|---|
| `adapters/base.py` | Framework-independent `RAGAdapter` ABC, `Capabilities`, `RAGResponse`, errors | done |
| `adapters/synthetic.py` | Native adapter over the simulated pipeline; declares unsupported params | done |
| `synthetic/corpus.py`, `pipeline.py`, `text.py` | Deterministic corpus (30 docs, 145 cases), chunking, indexes, retrieval, generator | done |
| `config/registry.py` | Dynamic `ParameterDefinition`s, validation, cross-parameter constraints, dependency normalisation, re-index detection | done (13 params) |
| `config/snapshot.py` | Frozen `ConfigSnapshot` (id, version, values, sha256, parent, description), JSON/YAML | done |
| `datasets/model.py` | `TestCase`, `DatasetVersion`, partition isolation, `quality_report` | done |
| `evaluation/metrics.py` | Pure metric functions (Recall/Precision@K, MRR, NDCG, hit rate, context precision/recall, percentiles) | done |
| `evaluation/evaluators.py` | Versioned evaluators + registry, claim-level hallucination, citation, cost, latency, `METRIC_CATALOG` | done |
| `evaluation/aggregate.py` | Means, P50/P95/P99, cost per (successful) answer, sample sizes | done |
| `experiments/runner.py` | Run one config over cases: retries, partial failure, per-run cost cap | done |
| `optimization/budget.py` | `Budget` (needs a hard limit), `BudgetTracker`, stop reasons | done |
| `optimization/objectives.py` | Objectives, min-max normalisation, constraints, `quality_first / cost_efficiency / balanced` | done |
| `optimization/search_space.py` | Ranges/choices over the registry, grid enumeration + explosion guard | done |
| `optimization/engine.py` | `OptimizationEngine` interface; `OptunaEngine` (random, TPE, NSGA-II), `GridEngine`; strict trial lifecycle, partial/duplicate/invalid handling, resume + `restore_history` (see `docs/ANALYTICS.md` s.1) | done |
| `optimization/prompt_optimizer.py` | Prompt-optimization seam: built-in `VersionedPromptSelector`; optional `DSPyPromptOptimizer` (seam only, unavailable without the extra + a bridge) | done / stub (DSPy) |
| `analytics/pareto.py`, `comparison.py`, `verdict.py` | Pareto front, paired bootstrap CIs (Holm-adjusted, effect sizes), legacy regression detection, honest verdict | done |
| `analytics/trial_table.py`, `stats.py`, `surrogate.py` | Holdout-refusing trial table; numpy-only statistics; small random-forest surrogate | done |
| `analytics/importance.py`, `sensitivity.py`, `correlation.py`, `interactions.py` | Parameter importance, sensitivity profiles + one-factor pairs, correlations, pairwise interactions - all with minimum-sample/confidence warnings | done |
| `analytics/tradeoffs.py`, `recommendations.py` | Pareto trade-off explanations; grounded, non-causal, deterministic recommendation engine | done |
| `analytics/experiments.py`, `regression.py`, `study_analytics.py` | Experiment comparison; configurable regression detector; study-level run/cache/persist of analyses | done |
| `service.py` | Orchestration: baseline -> loop -> validation -> single holdout -> report -> gated export | done |
| `persistence/` | SQLAlchemy models, `Database`, `Repository`, immutability guards | done (SQLite) |
| `api/app.py` | FastAPI app, structured errors, optional API key, analytics/comparison/prompt endpoints | done (subset) |
| `cli.py`, `demo.py` | `ragoptima demo / serve / analyze / params / algorithms`, shared demo wiring | done |

## 3. Key design decisions

1. **Adapters never import frameworks.** `RAGAdapter` (connect, health_check, get_capabilities,
   get_configuration, validate_configuration, apply_configuration, execute_query,
   get_execution_metadata, reset_configuration) is plain Python. `apply_configuration` must
   *raise* `UnsupportedParameterError` instead of silently ignoring a parameter, and
   `Capabilities.unsupported_parameters` is surfaced so an unsupported knob is never "tested".
   `SearchSpace.validate(registry, supported=...)` rejects such parameters before any spend.
2. **The registry is data, not code.** Parameters, ranges, steps, dependencies
   (`bm25_weight` only active for `hybrid`; `reranker_candidate_pool` only when reranking) and
   re-index flags live in `ConfigurationRegistry`. `normalize()` resets inactive parameters to
   defaults so equivalent configurations hash identically (this powers duplicate detection).
3. **Immutability.** `ConfigSnapshot` is a frozen pydantic model with a read-only mapping;
   changes go through `derive()` (new id, version+1, parent link). `DatasetVersion` is frozen
   and content-hashed. In the database, SQLAlchemy `before_update` / `before_delete` listeners
   raise `ImmutableRecordError` for snapshots, dataset versions, trials, trial cases and
   evaluations. (This is an ORM-level guard; it does not stop raw SQL.)
4. **Holdout isolation (defence in depth).**
   - `DatasetVersion.create` rejects overlapping partitions and duplicate (normalised)
     questions that straddle partitions (`LeakageError`).
   - The service hands the runner/optimizer only `PartitionedDataset.optimization_view()`, an
     object with no holdout accessor.
   - Holdout is reachable only through `PartitionedDataset.holdout(reason=...)`, which is
     counted and logged; the service calls it exactly once, after every search and selection
     query is finished, to evaluate the validation-selected winner and the baseline.
   - Tests: query-order audit (holdout queries strictly after the last search query, access
     count == 1), trials persisted only with `partition="train"`, and a *poisoned-holdout* test
     (holdout labels corrupted -> the selected configuration is identical).
5. **Selection protocol.** Optimizer sees *train*. The top-N feasible trials are re-evaluated on
   *validation*; the winner is the best feasible one there (train scores are optimistically
   biased by search). Holdout is then used only to report. Constraint-violating trials are
   never returned as "best" (but are fed to Optuna via `trial.set_constraint`).

   ```mermaid
   flowchart LR
       Baseline["Baseline eval<br/>(train)"] --> Search["Search loop<br/>Random / Grid / TPE / NSGA-II<br/>(train only)"]
       Search --> TopN["Top-N feasible trials"]
       TopN --> Validation["Re-evaluate on<br/>validation"]
       Validation --> Winner["Winner selected<br/>(best feasible on validation)"]
       Winner --> Holdout["Holdout eval<br/>(exactly once:<br/>winner + baseline)"]
       Holdout --> Verdict["Paired bootstrap comparison<br/>regression check<br/>honest verdict"]
       Verdict --> Export["Approved YAML export<br/>(nothing applied)"]

       classDef holdout fill:#fff4e5,stroke:#d9822b,color:#333;
       class Holdout holdout;
   ```
6. **Budgets are hard.** `Budget` refuses construction without at least one of `max_trials`,
   `max_seconds`, `max_cost`. `BudgetTracker.should_stop` projects the next trial with the most
   expensive trial so far (so `max_cost` is not exceeded after the first trial), baseline spend
   counts, and a *per-trial* `cost_limit` makes the runner abort a trial mid-way rather than
   overshoot. Failed trials still charge their cost. Duplicate configurations are served from a
   cache (cost 0) but still count toward `max_trials`; a streak of 50 duplicates ends the study
   with `search_space_exhausted`, so a cost-only budget cannot loop forever.
7. **Honest multi-objective semantics.** NSGA-II is true Pareto search (`strategy="pareto"`,
   returns the non-dominated feasible set, no scalarisation). Random and TPE optimize the
   weighted, min-max-normalised scalar score (`strategy="scalarized"`); this is stated in
   `get_optimization_state()`, the API and the report. Missing metrics normalise to the worst
   value.
8. **Honest verdicts.** `build_verdict` returns `confirmed` only if the holdout score improved,
   no regression thresholds fired, *and* a primary metric's paired-bootstrap 95% CI excludes
   zero with at least `min_pairs` samples. Otherwise `directional`, `improved_with_regressions`
   or `not_confirmed`. The CLI's last line prints this verdict text.
9. **Persistence.** Optuna studies persist to a per-study SQLite file so a study resumes after a
   restart (`resume_study`; budget counts earlier trials; a trial that was asked but never told
   is not counted). RAGOptima's own data (snapshots, dataset versions, studies, trials,
   evaluations, exports) is in one SQLAlchemy database.

## 4. Simulated RAG: how the landscape arises

`synthetic.pipeline` implements real mechanics over a template-generated corpus (30 contracts,
~2.0k words each, every one covering all 10 topics): fixed/recursive/semantic chunking, a BM25
index, a "pseudo-dense" concept-vector index (synonyms collapse to one concept; noise level
depends on `embedding_model`), hybrid and multi-query fusion, a feature-coverage reranker and a
rule-based generator whose faithfulness/verbosity depend on `system_prompt_version`,
`temperature`, `max_output_tokens`, retrieval coverage and `abstention_threshold`. Latency
and token cost are deterministic formulas of the work done (SHA-256 seeded jitter). The same
`(config, query)` always gives the same result.

`tests/test_landscape.py` pins which trade-offs from the spec *are* reproduced:

| Spec item | Reproduced? |
|---|---|
| Larger chunks give more complete context (context recall up) | yes (costs ~2x tokens) |
| Excessive top-k lowers context precision and raises cost/latency | yes |
| Reranking improves ranking (MRR) at a latency price | yes |
| Poor prompt / high temperature lowers correctness, raises hallucination | yes |
| Excessive generation length raises cost and latency | yes |
| Poor retrieval causes unsupported answers | yes |
| Abstention threshold trades hallucination against correctness | yes |
| Sparse (BM25) is blind to synonyms; dense/hybrid repair it | yes |
| **Small chunks improve context precision** | **no** - not reproduced at chunk-level context precision |
| **Hybrid beats dense on recall** | **no** - hybrid ~ dense here; exact-code queries are solved equally by every strategy |

These two gaps are honest limitations of the simulation, not hidden.

## 5. Evaluation

Metrics are defined (definition, formula, inputs, aggregation, limitations) in
`evaluation.evaluators.METRIC_CATALOG` and tagged measured / estimated / reference. Retrieval
and answer metrics are *reference-based* against dataset labels and return `None` when labels
are missing (never invented); aggregation reports per-metric sample sizes. The hallucination
evaluator is claim-level (sentence -> lexical containment in retrieved chunks, with evidence
ids and confidence) plus fabricated-citation and answered-an-unanswerable checks. It is a
lexical heuristic, **not** an LLM judge. Cost uses a configurable `PricingTable` whose default
is explicitly illustrative.

## 6. API surface (implemented subset)

`GET /health`, `GET /api/application/capabilities`, `GET /api/configurations/parameters`,
`POST /api/configurations/validate`, `GET /api/datasets/demo/statistics`,
`POST /api/evaluations/baseline`, `GET /api/evaluations[/{id}]`,
`POST /api/optimization/start` (synchronous, capped at 200 trials),
`GET /api/optimization/{id}[/trials|/best-trials|/pareto-frontier|/comparison]`,
`GET /api/reports/{id}`, `POST /api/optimization/{id}/export` (needs `approved_by` and a holdout
evaluation; returns the configuration, applies nothing). Errors: `{"error": {"code", "message"}}`.

Analytics (phases 6-7, train-partition data only; details in [docs/ANALYTICS.md](docs/ANALYTICS.md)):
`GET /api/optimization/{id}/parameter-importance|sensitivity|correlations|interactions|tradeoffs|recommendations`,
`GET /api/optimization/{id}/analyses`, `GET /api/analyses/{id}`,
`POST|GET /api/reports/{id}/analytics`, `POST|GET /api/comparisons[/{id}]`,
`GET /api/prompt-optimizers`, `POST /api/prompt-optimizers/select`. Results are stored in the
append-only `analysis_results` / `comparisons` tables and served from storage on identical requests.
Optional `X-API-Key` auth (`/health` stays open). Pagination/sorting/filtering on trials.

## 7. Persistence and PostgreSQL

Local default: SQLite (`./data/ragoptima.db`). Models use only portable types (`JSON`, `String`,
`Float`, `Boolean`, `DateTime`) with UUID string keys and foreign keys, so the same models are
intended to run on PostgreSQL (`postgresql+psycopg://...`) with `JSON` -> `JSONB`.
**Not verified:** no PostgreSQL driver is pinned, the schema is created with `create_all`, and
there are **no Alembic migrations**. Treat PostgreSQL as a documented target, not a tested one.

## 8. Optional LLM-judge evaluator (RAGAS)

`ragoptima.evaluation.ragas_evaluator.RagasEvaluator` wraps [RAGAS](https://github.com/explodinggradients/ragas)
to score `ragas_faithfulness`, `ragas_answer_relevancy` and `ragas_context_precision` (all
labelled `llm_judge`, never confused with this package's deterministic `faithfulness` /
`context_precision` metrics). It is **not** part of `default_evaluators()` and is **not** used by
`ragoptima demo` or `ragoptima serve`:

- It needs a real LLM - by default a local Ollama model (`ollama pull llama3.2` +
  `ollama pull nomic-embed-text`), or any LangChain chat/embeddings model passed in explicitly -
  which breaks milestone 1's no-paid-API, fully-deterministic guarantee.
- LLM-judge scores are not perfectly reproducible run to run, unlike every other evaluator here.
- Judge calls are comparatively slow/costly, so it is meant for a handful of finalist
  configurations (validation/holdout), never inside a large search loop.

Install with `pip install ragoptima[ragas]`. See `src/ragoptima/evaluation/ragas_evaluator.py`
for usage; `tests/test_ragas_evaluator.py` covers everything that doesn't require a live LLM.

## 9. Not built (be aware)

- **Frontend** (Next.js dashboard, all 11 pages): not started.
- **Celery / Redis / background workers**, pause/resume/cancel *API* endpoints, parallel
  trials: not built. Optimization via the API is synchronous; execution is sequential.
  (`OptimizationService.cancel()` exists and is tested at service level only.)
- **LangChain and LlamaIndex adapters, black-box HTTP adapter, OpenAI/Azure/HF providers,
  live-LLM demo:** only the `RAGAdapter` extension point exists. DSPy prompt optimization is a
  seam only (`optimization/prompt_optimizer.py`): reported unavailable without the `dspy` extra
  *and* a compile bridge; no DSPy run was performed.
- **Evaluators:** an opt-in LLM-as-judge evaluator exists (section 8, RAGAS-based) but is not
  wired into the demo/API/search loop by default; no semantic-similarity metric, judge
  calibration, human review or evaluator-disagreement reporting.
- **Registry coverage:** 13 of the spec's ~40 parameters; the rest are listed as unsupported by
  the synthetic adapter. Search-space/dataset CRUD, CSV/JSON/JSONL import, dataset versioning
  APIs, and applications/search-space/configuration-version REST endpoints are not built.
- **Analytics:** parameter importance, sensitivity, correlations, interactions, trade-off
  explanations, recommendations, comparisons and the configurable regression detector exist
  (docs/ANALYTICS.md) but: no SHAP/fANOVA (a numpy random-forest surrogate and variance-explained
  are used instead), pairwise interactions only, no plots, associations not causal effects, and
  small studies rarely yield significant parameter-level findings (the engine says so).
- **Security/governance:** no RBAC/tenants/orgs, rate limiting, SSRF guard (no outbound
  connectors exist yet), encryption of connection secrets, audit trail, PII redaction.
- **Database:** no Alembic migrations, most of the spec's ~50 tables absent (twelve tables exist).
- **Observability:** standard `logging` only (no OpenTelemetry), no GitHub Actions.
- **Docs:** README, ARCHITECTURE and IMPLEMENTATION_PLAN only (no API/DEVELOPMENT/SECURITY/...).
- Docker artefacts were written but **not built or run** in this environment.
