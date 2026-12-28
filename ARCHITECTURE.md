# RAGOptima architecture (all merged phases)

Status legend: **[done]** implemented and tested · **[stub]** interface only · **[todo]** not built.
Section 12 lists what is explicitly absent; nothing is faked. The repository integrates four
formerly independent tracks - connectors/catalog (section 9.1), optimization intelligence and
analytics (9.2), the platform (section 10) and the frontend (section 11) - on top of the
optimization core (sections 1-8). Per-area detail lives in [docs/CONNECTORS.md](docs/CONNECTORS.md),
[docs/DATASETS.md](docs/DATASETS.md), [docs/ANALYTICS.md](docs/ANALYTICS.md),
[docs/FRONTEND.md](docs/FRONTEND.md), [docs/SECURITY.md](docs/SECURITY.md) and
[docs/API.md](docs/API.md).

## 1. What the optimization core proves

Given a RAG application (behind a `RAGAdapter`), an evaluation dataset and a search space,
RAGOptima runs real experiments, learns from them (Optuna TPE / NSGA-II), and finds a
configuration that beats the baseline, then validates it once on an untouched holdout set.
By default an optimization study runs against a **deterministic simulated legal RAG** - every
number it produces (retrieval, "LLM" answers, latency, cost) is simulated and labelled as such.
A request may instead name, by explicit optional ids, a registered application (black-box HTTP,
LangChain, LlamaIndex), an imported dataset version and a saved search-space version of the
caller's own tenant (section 9.1, "Study targets"); those studies are labelled as live
measurements. No paid API is used anywhere.

## 2. Component map

```mermaid
flowchart TD
    UI["Next.js frontend<br/>(11 screens)"] -->|HTTP, /backend proxy| API
    CLI["CLI<br/>(ragoptima)"]
    API["FastAPI<br/>(ragoptima.api.app + routers)"]
    PLAT["Platform guard<br/>auth · RBAC · tenancy · jobs · audit"]
    SVC["OptimizationService<br/>(ragoptima.service)"]
    CAT["Catalog services<br/>applications · configurations · search spaces · datasets · baselines"]
    ANA["Analytics<br/>importance · sensitivity · recommendations · comparisons"]

    CLI --> SVC
    API --> PLAT --> SVC
    API --> CAT
    API --> ANA

    SVC -->|baseline / trials| Runner["ExperimentRunner<br/>retries, cost cap"]
    SVC -->|search| Engine["OptimizationEngine (interface)<br/>Random · Grid · TPE · NSGA-II"]
    SVC -->|validation / holdout / report / export| Verdict["comparison · regressions · verdict · pareto"]
    ANA -->|train-partition trials only| Persistence

    Runner --> Adapter["RAGAdapter<br/>(interface)"]
    Engine --> OptStore[("Optuna storage<br/>(SQLite / PostgreSQL)")]
    Engine --> Budget["BudgetTracker<br/>(hard stops)"]
    Engine --> Objectives["ObjectiveSet<br/>normalization, constraints, 3 presets"]
    Engine --> SearchSpace["SearchSpace<br/>(over ConfigurationRegistry)"]

    Adapter --> Synthetic["SyntheticRAGAdapter"]
    Adapter --> BB["BlackBoxHttpAdapter<br/>SSRF-guarded HTTP connector"]
    Adapter --> Ext["LangChain · LlamaIndex adapters<br/>(optional extras)"]
    CAT --> BB
    Synthetic --> Pipeline["synthetic.pipeline<br/>chunking · BM25 · pseudo-dense · rerank · rule-based generator"]

    subgraph Supporting["Supporting modules"]
        Evaluators["EvaluatorRegistry + metadata<br/>retrieval · answer · hallucination · citation · cost · latency"]
        Registry["ConfigurationRegistry + ConfigSnapshot<br/>immutable, hashed, JSON/YAML"]
        Dataset["Dataset model<br/>TestCase · DatasetVersion (content-hashed) · partitions · leakage checks"]
        Persistence[("Persistence<br/>SQLAlchemy 2 models + repositories<br/>SQLite · PostgreSQL · Alembic 0001-0004")]
    end

    Runner --> Evaluators
    SearchSpace --> Registry
    SVC --> Dataset
    SVC --> Persistence
    CAT --> Persistence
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
| `datasets/formats.py`, `partition.py`, `leakage.py`, `analysis.py` | CSV/JSON/JSONL import-export (formula-injection safe), stratified/seeded partitioning, exact/near-duplicate/group leakage checks, statistics and quality reports | done |
| `connectors/` (`spec`, `paths`, `ssrf`, `http`, `blackbox`, `secrets`) | Declarative black-box HTTP connector definition, restricted path language, egress policy / SSRF-guarded client, `env:NAME` secret references | done |
| `adapters/registry.py`, `adapters/extensions/` | Adapter factory registry, optional LangChain / LlamaIndex adapters (operator-registered factories) | done (extras not live-tested) |
| `catalog/` | Services for applications, configurations (versioned, diffable), custom parameters/constraints, search spaces, datasets, baselines; catalog audit events | done |
| `evaluation/metrics.py` | Pure metric functions (Recall/Precision@K, MRR, NDCG, hit rate, context precision/recall, percentiles) | done |
| `evaluation/evaluators.py`, `metadata.py` | Versioned evaluators + registry, claim-level hallucination, citation, cost, latency, `METRIC_CATALOG`, evaluator/metric metadata for the catalog API | done |
| `evaluation/aggregate.py` | Means, P50/P95/P99, cost per (successful) answer, sample sizes | done |
| `experiments/runner.py` | Run one config over cases: retries, partial failure, per-run cost cap | done |
| `optimization/budget.py` | `Budget` (needs a hard limit), `BudgetTracker`, stop reasons | done |
| `optimization/objectives.py` | Objectives, min-max normalisation, constraints, `quality_first / cost_efficiency / balanced` | done |
| `optimization/search_space.py`, `search_space_analysis.py` | Ranges/choices over the registry, grid enumeration + explosion guard, search-space analysis | done |
| `optimization/engine.py` | `OptimizationEngine` interface; `OptunaEngine` (random, TPE, NSGA-II), `GridEngine`; strict trial-state semantics, circuit breaker, resumable | done |
| `optimization/prompt_optimizer.py` | Prompt-optimizer seam (`versioned_selector`; DSPy is an optional seam only) | done (seam) |
| `analytics/pareto.py`, `comparison.py`, `verdict.py`, `regression.py` | Pareto front, paired bootstrap CIs, configurable regression detector, honest verdict | done |
| `analytics/importance.py`, `sensitivity.py`, `correlation.py`, `interactions.py`, `tradeoffs.py`, `recommendations.py`, `study_analytics.py`, `trial_table.py` | Train-only parameter importance, sensitivity, correlations, interactions, trade-off explanations, grounded recommendations, stored results | done |
| `service.py` | Orchestration: baseline -> loop -> validation -> single holdout -> report -> gated export; resume; analytics facade | done |
| `persistence/` | SQLAlchemy models (core, platform, catalog), `Database`, repositories, immutability guards, Alembic migrations 0001-0004 | done (SQLite + PostgreSQL 16) |
| `api/app.py`, `api/routers/` | FastAPI app, structured errors, legacy API key; routers for applications/connectors, configurations, search spaces, datasets, evaluators/baselines | done |
| `api/platform.py`, `orchestration/`, `security/`, `observability/` | See section 10 | done |
| `cli.py`, `cli_platform.py`, `demo.py` | `ragoptima demo / serve / params / algorithms / db / keys / secrets / worker / beat / jobs / retention` | done |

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

## 6. API surface (full reference in [docs/API.md](docs/API.md))

| Area | Endpoints (prefix `/api` unless noted) | Source |
|---|---|---|
| Health | `/health` (legacy), `/health/live`, `/health/ready` | `api/app.py`, `api/platform.py` |
| Core optimization | `application/capabilities`, `evaluations/baseline`, `evaluations[/{id}]`, `optimization/start` (synchronous, capped at 200 trials), `optimization/{id}[/trials\|/best-trials\|/pareto-frontier\|/comparison]`, `reports/{id}`, `optimization/{id}/export` (needs `approved_by` and a holdout evaluation; returns the configuration, applies nothing) | `api/app.py` |
| Connectors / applications | `connectors/types`, `connectors/validate`, `applications` CRUD, `applications/{id}/test-connection\|capabilities\|preview-request\|baseline` | `routers/connectors.py` |
| Configurations | `configurations/parameters` (+ custom parameters), `constraints`, `registry/export\|import`, `configurations/validate`, configuration CRUD, `versions`, `history`, `diff`, `import\|export` | `routers/configurations.py` |
| Search spaces | `search-spaces` CRUD, `validate`, `import`, `versions`, `export` | `routers/search_spaces.py` |
| Datasets | `datasets` CRUD, `import`, `versions`, `duplicate`, `cases`, `statistics`, `quality`, `export` (holdout needs `reveal_holdout` + reason, audited) | `routers/datasets.py` |
| Evaluators | `evaluators`, `metrics`, `baselines`, catalog `audit` | `routers/evaluation.py` |
| Analytics | `optimization/{id}/parameter-importance\|sensitivity\|correlations\|interactions\|tradeoffs\|recommendations\|analyses`, `analyses/{id}`, `reports/{id}/analytics`, `comparisons`, `prompt-optimizers[/select]` | `api/app.py` |
| Platform | `jobs/optimization`, `jobs[/{id}][/pause\|resume\|cancel]`, `admin/api-keys`, `connection-settings`, `audit/events\|verify`, `admin/jobs/recover`, `admin/retention/run` | `api/platform.py` |

Errors: `{"error": {"code", "message"}}`. Pagination/sorting/filtering on trials. When
`auth_mode=api_key` every route sits behind authentication/RBAC/tenant checks (section 10); the
legacy single `--api-key` still protects every router when platform auth is off.

## 7. Persistence and PostgreSQL

Local default: SQLite (`./data/ragoptima.db`). Models use only portable types (`JSON`, `String`,
`Float`, `Boolean`, `DateTime`) with UUID string keys and foreign keys. **PostgreSQL 16 is
verified** (psycopg 3 driver pinned and shipped; schema, migrations, concurrent job claims, the
audit chain and complete studies run against a real server in `tests/test_integration_postgres.py`
and `tests/test_full_stack_e2e.py`). Columns use the generic `JSON` type (PostgreSQL `json`, not
`jsonb`): deliberate, since nothing queries inside the documents yet.

Schema management: **Alembic** migrations ship inside the package (`persistence/migrations/`):
`0001` core (7 tables: snapshots, dataset versions, studies, trials, trial cases, evaluations,
exports), `0002` platform (5: jobs, API keys, audit events, connection settings, resource
owners), `0003` integrated catalog/analytics (12: applications, custom parameters, custom
constraints, configuration meta, search spaces, search-space versions, datasets, dataset version
links, catalog audit events, evaluation meta, analysis results, comparisons) = **24 tables**.
`0003` is **frozen explicit DDL** (it imports neither the ORM models nor `MetaData`; a test pins
this) and check-first (it skips tables that already exist) so milestone-1/catalog-era SQLite
files can be adopted with `ragoptima db stamp 0001 && ragoptima db upgrade`. `0004` adds catalog
tenancy: `tenant_id` on applications, datasets, search spaces, configuration metadata, custom
parameters/constraints and the catalog audit (existing rows -> `default`, the built-in demo
records -> the reserved `_builtin` tenant), per-tenant unique names and a composite
`(tenant_id, id)` key for custom parameters/constraints. `ragoptima db upgrade` applies the
chain, `ragoptima db check` fails on drift, and `create_all` remains only for SQLite dev/test.
Optuna storage is per-study SQLite by default or, for multi-worker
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

## 9. Connectors, catalog and analytics

### 9.1 Connectors and catalog (`connectors/`, `adapters/`, `catalog/`, `datasets/`, `api/routers/`)

- **Application types** (`GET /api/connectors/types`): `synthetic` (built in, read-only),
  `blackbox_http`, `langchain`, `llamaindex`. The last two reference an *operator-registered*
  factory by name (code, not API input) and need the `langchain` / `llamaindex` extras.
- **Black-box HTTP connector.** A declarative spec (request template, response paths, parameter
  mapping with modes `per_request` / `reindex` / `infrastructure`, auth, timeouts, retries,
  limits) is validated at save time and compiled into a `RAGAdapter`. Paths use a restricted
  language (`a.b`, `a[0]`, `a[*]`); nothing is evaluated. Unsupported parameters are declared,
  never silently accepted, so the search-space validator rejects them before any spend.
- **SSRF / egress policy** is *server configuration* (`egress_*` settings), not part of a
  connector definition, so a definition cannot loosen it. Per request: resolve the host, require
  every address to pass (private, loopback, link-local, metadata, reserved ranges blocked unless
  explicitly allowed), connect to the validated IP (Host/SNI preserved), no redirects, no env
  proxies, no compression, size and time limits; error messages omit resolved IPs and scrub
  secret values. Secrets are references: `env:NAME` (never the platform's own `RAGOPTIMA_*`
  variables; optionally restricted by `RAGOPTIMA_CONNECTOR_ENV_ALLOWLIST`) or
  `conn:NAME#KEY` (a field of the *same tenant's* Fernet-encrypted connection settings, resolved
  just-in-time). The guard is application level - pair it with network egress filtering.
- **Catalog services** persist applications, configurations (immutable versions, history, diff,
  import/export), custom parameters and constraints, search spaces (versioned) and datasets
  (numbered immutable versions of `DatasetVersion`; import with per-row error reporting,
  formula-injection-safe CSV, stratified partitioning, leakage and quality checks). Holdout cases
  stay hidden by default; revealing them needs an explicit reason and is audited. Catalog
  mutations are written to `catalog_audit_events`.
- **Evaluator catalog** (`/api/evaluators`, `/api/metrics`) exposes the existing evaluator and
  `METRIC_CATALOG` metadata; `/api/baselines` runs a baseline of a registered application on
  train/validation (never holdout). Unknown token usage yields an *undefined* cost, not zero.
- **Tenancy.** `Catalog.for_tenant(tenant_id)` is the only way services are reached from the API
  and from workers: a tenant-bound `CatalogRepository` reads the tenant's rows plus the read-only
  rows of the reserved `_builtin` tenant and writes only the tenant's own; a foreign row is
  indistinguishable from a missing one (404). Configuration snapshots are immutable, shared
  content: they are reachable through their owner (catalog metadata row, else the study or
  evaluation they were created for). Dataset content is shared by hash across tenants but only
  reachable through an owned dataset record.
- **Study targets.** `TargetSelection` (ids only, stored in the study spec) -> `resolve_target`
  (`catalog/targets.py`): tenant-scoped lookups, the adapter is built through the secure
  connector path (egress policy; secret references resolved for the same tenant), connected
  (capability discovery) and health-checked, and the result is an `OptimizationService.for_target`
  with the application's own registry, its connected adapter and the immutable dataset version.
  Before the first trial the service refuses: search-space parameters the application does not
  support (with the reason), an infrastructure-only parameter, a base configuration the adapter
  rejects, a dataset version without train/validation/holdout cases, a saved search space linked
  to another application, and (after the baseline) a `max_cost`-only budget the application
  cannot honour because it reports no token usage. A baseline that cannot be answered fails the
  study before any trial. The study spec records what the ids resolved to (versions, hashes, the
  registry and capabilities) so it is reproducible and so analytics use the right registry.
  Jobs pin dataset/search-space versions at submit time; the worker resolves them again for the
  job's own tenant (`JobExecutor.target_resolver`), so the same code path serves thread, inline
  and Celery workers (a worker builds its catalog from `RAGOPTIMA_*` settings + the database).

### 9.2 Optimization intelligence and analytics (`analytics/`, `optimization/`, `service.py`)

- **Engine hardening.** Strict trial-state errors, one outstanding suggestion per engine,
  non-finite metrics handled explicitly (partial results are infeasible, never best), a
  consecutive-failure circuit breaker and resumable studies whose budget counts earlier trials.
- **Analytics** (all train-partition trials only, deterministic per seed, numpy only; results are
  stored in `analysis_results`): parameter importance (variance explained + permutation),
  sensitivity profiles, correlations, pairwise interactions, Pareto trade-off explanations and
  grounded recommendations linked to supporting trial ids. They never read the holdout, never
  call an adapter and are never fed back into an optimizer. They report associations, not causes,
  and say so when a study is too small.
- **Comparison and regression.** `/api/comparisons` runs paired bootstrap comparisons of two
  stored evaluations with Holm correction and a configurable regression detector; results are
  stored in `comparisons`.
- **Prompt-optimizer seam.** `versioned_selector` selects among candidate prompt versions on
  train/validation only; DSPy is an optional extra and a seam only.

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
   table: unknown mutations need `run`, path-parameter ids (study, evaluation, job, analysis,
   comparison) are tenant-checked automatically, evaluation ids in a comparison request body and
   the comparison listing are filtered by owner, and foreign resources answer 404. Catalog
   records (applications, datasets, configurations, search spaces, baselines) are *not*
   tenant-scoped - see section 12.
7. **Local fallback stays first-class.** Defaults (inline execution, no auth, SQLite)
   reproduce milestone-1 behaviour; the same executor code path runs in all three backends.

Failure modes and tests: see docs/API.md (job semantics), docs/SECURITY.md (threat model) and
`tests/test_orchestration.py`, `test_orchestration_real.py`, `test_celery_integration.py`,
`test_integration_postgres.py`, `test_full_stack_e2e.py` (SIGKILL of a real worker) and
`test_integration_all_domains.py` (RBAC and tenancy across every merged domain in one app).

## 11. Frontend (`frontend/`)

Next.js 16 (App Router), strict TypeScript, Tailwind 4, TanStack Query, Zod, Recharts and React
Flow. Eleven screens: Overview, Applications, Configuration Studio, Dataset Studio, Experiment
Builder, Live Optimization, Experiment Explorer, Comparison Studio, Parameter Insights,
Recommendations, Reports. Every number is fetched from the backend and validated against Zod
schemas (contract drift surfaces as an error, not bad UI). The browser talks to the API through a
same-origin `/backend` rewrite (the backend has CORS middleware but it is off unless
`RAGOPTIMA_CORS_ALLOWED_ORIGINS` lists explicit origins), sends `X-API-Key` from
`sessionStorage`, and runs under a per-request-nonce CSP. Controls the UI cannot serve are
rendered as disabled "Not yet supported" buttons that never fire a request.

Current wiring: the screens use the milestone-1 endpoints and the catalog, connector, analytics
and job endpoints of sections 9-10 (applications, configuration versions, search spaces, datasets,
background jobs with pause/resume/cancel, importance/sensitivity/recommendations, paired
comparisons, analytics report) and registered-target studies/jobs (Experiment Builder selectors for
application, dataset + version, saved search space + version). The studies list uses the documented
`GET /api/optimization` (falling back to the `/api/studies` alias). See [docs/FRONTEND.md](docs/FRONTEND.md)
for the screen-to-endpoint map, a11y notes and the test setup (240 Vitest tests; Playwright e2e
against a stateful mocked backend, plus a live suite).

## 12. Not built / known limitations

- **Simulated benchmark.** The only application studies run against is the synthetic legal RAG.
  No live LLM, vector store, OpenAI/Azure/HF provider or live-LLM demo. Black-box HTTP was tested
  against a local HTTP server; LangChain/LlamaIndex against real `langchain-core` /
  `llama-index-core` objects; neither against a real LLM or vector store. The optional extras
  (`langchain`, `llamaindex`, `ragas`, `dspy`) are not live-tested.
- **Registered targets are verified against a local HTTP server**, not a real vendor product;
  LangChain/LlamaIndex targets work only in a process that registered their factories.
  Per-tenant egress allow-lists do not exist (one server-wide policy).
- **No automatic production mutation.** Export returns an approval-gated file; nothing is applied.
- **Parallel trials within one study** (Optuna `constant_liar`): not built; trials of a study run
  sequentially. Concurrency is across jobs. Grid searches are not resumable; pause/cancel are
  cooperative at trial boundaries.
- **Tenancy** is enforced in the application layer for every resource (catalog records,
  studies, evaluations, jobs, analyses, comparisons, API keys, connection settings, both audit
  trails); there is no database row-level security, and the built-in demo records are shared.
- **Evaluators:** an opt-in RAGAS LLM judge exists (section 8) but is not wired into the
  demo/API/search loop; no semantic-similarity metric, judge calibration, human review or
  disagreement reporting.
- **Registry coverage:** 13 built-in parameters of the spec's ~40; the rest are unsupported by the
  synthetic adapter (custom parameters can be declared through the catalog API).
- **Analytics:** associations on sampled trials, not causal claims; no SHAP; pairs-only
  interactions; the optimizer never consumes the analytics.
- **Security/governance:** SSO/OIDC, MFA, database row-level security, field-level encryption of
  experiment data and write-time PII redaction of stored cases are not built (docs/SECURITY.md
  has the exact boundary). The SSRF guard is application level.
- **Database:** 24 tables exist; the spec's ~50 do not. Migrations `0001`-`0003` are explicit
  DDL; `0004` adds catalog tenancy (section 7).
- **Observability:** traces/metrics are only exercised against in-memory exporters, never a real
  OTLP collector.
- **Frontend:** see section 11 (unwired catalog/analytics/job endpoints - the backend now offers
  the list-studies endpoint and optional CORS - no progress streaming, light theme only, no
  Docker image).
- **Docker artefacts are statically validated but were never built or run** (no Docker daemon).
