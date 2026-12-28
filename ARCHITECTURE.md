# RAGOptima architecture (milestone 1: backend tracer bullet)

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
| `optimization/engine.py` | `OptimizationEngine` interface; `OptunaEngine` (random, TPE, NSGA-II), `GridEngine` | done |
| `analytics/pareto.py`, `comparison.py`, `verdict.py` | Pareto front, paired bootstrap CIs, regression detection, honest verdict | done |
| `service.py` | Orchestration: baseline -> loop -> validation -> single holdout -> report -> gated export | done |
| `persistence/` | SQLAlchemy models, `Database`, `Repository`, immutability guards | done (SQLite) |
| `api/app.py` | FastAPI app, structured errors, optional API key | done (subset) |
| `cli.py`, `demo.py` | `ragoptima demo / serve / params / algorithms`, shared demo wiring | done |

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

## 6. API surface (implemented subset; full reference in [docs/API.md](docs/API.md))

`GET /health`, `GET /api/application/capabilities`, `GET /api/configurations/parameters`,
`POST /api/configurations/validate`, `GET /api/datasets/demo/statistics`,
`POST /api/evaluations/baseline`, `GET /api/evaluations[/{id}]`,
`POST /api/optimization/start` (synchronous, capped at 200 trials),
`GET /api/optimization/{id}[/trials|/best-trials|/pareto-frontier|/comparison]`,
`GET /api/reports/{id}`, `POST /api/optimization/{id}/export` (needs `approved_by` and a holdout
evaluation; returns the configuration, applies nothing). Errors: `{"error": {"code", "message"}}`.
Pagination/sorting/filtering on trials. The platform layer (section 10) adds background jobs
(`/api/jobs/...`), API keys, connection settings, audit, `/health/live`, `/health/ready`, and
puts every route behind authentication/RBAC/tenant checks when `auth_mode=api_key`.

## 7. Persistence and PostgreSQL

Local default: SQLite (`./data/ragoptima.db`). Models use only portable types (`JSON`, `String`,
`Float`, `Boolean`, `DateTime`) with UUID string keys and foreign keys. **PostgreSQL 16 is
verified** (psycopg 3 driver pinned and shipped; schema, migrations, concurrent job claims, the
audit chain and complete studies run against a real server in `tests/test_integration_postgres.py`
and `tests/test_full_stack_e2e.py`). Columns use the generic `JSON` type (PostgreSQL `json`, not
`jsonb`): deliberate, since nothing queries inside the documents yet.

Schema management: **Alembic** migrations ship inside the package
(`persistence/migrations/`, revisions `0001` core, `0002` platform); `ragoptima db upgrade`
applies them, `ragoptima db check` fails on drift, and `create_all` remains only for
SQLite dev/test. Optuna storage is per-study SQLite by default or, for multi-worker
deployments, a **dedicated** PostgreSQL database (`RAGOPTIMA_OPTUNA_STORAGE_URL`) - Optuna's
own `studies`/`trials` tables collide with ours otherwise.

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
- **Parallel trials within one study** (Optuna `constant_liar`): not built; trials of a study
  run sequentially. Concurrency is across jobs (section 10).
- **LangChain and LlamaIndex adapters, black-box HTTP adapter, OpenAI/Azure/HF providers,
  DSPy prompt optimization, live-LLM demo:** only the `RAGAdapter` extension point exists.
- **Evaluators:** an opt-in LLM-as-judge evaluator exists (section 8, RAGAS-based) but is not
  wired into the demo/API/search loop by default; no semantic-similarity metric, judge
  calibration, human review or evaluator-disagreement reporting.
- **Registry coverage:** 13 of the spec's ~40 parameters; the rest are listed as unsupported by
  the synthetic adapter. Search-space/dataset CRUD, CSV/JSON/JSONL import, dataset versioning
  APIs, and applications/search-space/configuration-version REST endpoints are not built.
- **Analytics:** no parameter-importance / sensitivity / SHAP module, no recommendation engine,
  no plots.
- **Security/governance:** SSO/OIDC, MFA, SSRF guard (no outbound connectors exist yet),
  database row-level security, field-level encryption of experiment data and write-time PII
  redaction of stored cases are not built (see docs/SECURITY.md for the exact boundary).
- **Database:** most of the spec's ~50 tables are absent (12 tables exist: 7 core + 5 platform).
- **Observability:** traces/metrics are implemented but only exercised against in-memory
  exporters, never a real OTLP collector.
- Docker artefacts are statically validated but **not built or run** in this environment.

## 10. Platform layer: orchestration, security, observability

```mermaid
flowchart TD
    Client[Client] --> MW[Middleware: request-id · metrics · audit · rate limit]
    MW --> Guard[Guard: authenticate → RBAC → tenant check]
    Guard --> H[Handlers<br/>api/app.py + api/platform.py]
    H -->|sync fallback| SVC[OptimizationService]
    H -->|submit / pause / resume / cancel| MGR[JobManager]
    MGR --> STORE[(JobStore<br/>jobs table = source of truth)]
    MGR -->|dispatch job id| BE{JobBackend}
    BE -->|inline| EX
    BE -->|thread pool| EX
    BE -->|Celery + Redis| W[Worker process]
    W --> EX[JobExecutor<br/>claim · heartbeat · retry · pause · cancel · recover]
    EX --> SVC
    EX --> STORE
    SVC --> DB[(Application DB<br/>SQLite / PostgreSQL)]
    SVC --> OPT[(Optuna storage<br/>checkpoint)]
    BEAT[Celery beat<br/>recover every 60s · retention] --> MGR
    H --> AUD[(audit_events<br/>hash chain)]
    EX --> AUD
    H --> SEC[(connection_settings<br/>Fernet-encrypted)]
    EX -.spans/metrics.-> OTEL[OpenTelemetry]
    H -.-> OTEL
```

Design decisions:

1. **The database is the queue's truth, the broker only delivers ids.** `JobStore.claim` is an
   atomic `queued → running` compare-and-set that also enforces the global and per-tenant
   concurrency limits (PostgreSQL: advisory lock). Redelivery, visibility-timeout replays and
   duplicate sends find a non-queued job and do nothing - at-least-once delivery becomes
   exactly-once execution.
2. **Leases, not locks.** A running job heart-beats (`job_heartbeat_seconds`); if it stops for
   `job_lease_seconds` the recovery pass atomically re-checks staleness and re-queues it
   (honouring pending pause/cancel and the attempt budget). A worker that lost its lease gets
   `LeaseLost` on its next write and abandons the attempt without overwriting the new owner.
3. **Resume = rebuild from checkpoint.** Every trial is persisted (application DB + Optuna)
   before the next starts. Pause, retry and crash recovery all call
   `OptimizationService.resume_study`, so completed trials are never re-run and elapsed time,
   cost and best score carry over.
4. **Holdout safety beats convenience.** A study whose holdout evaluation exists is never
   re-finalised after a crash; the job fails loudly instead.
5. **Grid search is not resumable** (no engine state): pause is refused, a retry starts a fresh
   study and marks the partial one `superseded`.
6. **Security is a default, not an opt-in per route.** One global guard + a central route
   table: unknown mutations need `run`, path-parameter ids are tenant-checked automatically,
   and foreign resources answer 404.
7. **Local fallback stays first-class.** Defaults (inline execution, no auth, SQLite)
   reproduce milestone-1 behaviour; the same executor code path runs in all three backends.

Failure modes and tests: see docs/API.md (job semantics), docs/SECURITY.md (threat model) and
`tests/test_orchestration.py`, `test_orchestration_real.py`, `test_celery_integration.py`,
`test_integration_postgres.py`, `test_full_stack_e2e.py` (SIGKILL of a real worker).
