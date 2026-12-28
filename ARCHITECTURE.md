# RAGOptima architecture (milestone 1 backend + phases 2-4: connectors, configuration, datasets)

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
    Adapter --> BlackBox["BlackBoxHTTPAdapter<br/>declarative spec · SSRF guard"]
    Adapter --> Ext["LangChain / LlamaIndex adapters<br/>(optional extras)"]
    AdapterReg["AdapterRegistry"] --> Adapter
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

    API --> Catalog["Catalog services<br/>applications · parameters · configurations ·<br/>search spaces · datasets · baselines"]
    Catalog --> AdapterReg
    Catalog --> Dataset
    Catalog --> Registry
    Catalog --> CatalogDB[("Catalog tables<br/>(persistence.catalog_models)")]
```

### Package layout (`src/ragoptima/`)

| Package / module | Responsibility | Status |
|---|---|---|
| `adapters/base.py` | Framework-independent `RAGAdapter` ABC, `Capabilities`, `RAGResponse`, errors | done |
| `adapters/synthetic.py` | Native adapter over the simulated pipeline; declares unsupported params | done |
| `adapters/registry.py` | `AdapterRegistry`: native types (`synthetic`, `blackbox_http`) + optional `langchain` / `llamaindex`; operator-registered extension factories | done |
| `adapters/extensions/` | `LangChainRAGAdapter`, `LlamaIndexRAGAdapter` (lazy imports, `ExtensionNotAvailableError` with install hint) | done (tested with the real libraries and with them masked) |
| `connectors/` | Declarative black-box HTTP connector: `spec` (strict pydantic), `paths` (tiny path language), `ssrf` (egress policy), `http` (IP-pinned client), `blackbox` (adapter), `secrets` (env refs) | done |
| `synthetic/corpus.py`, `pipeline.py`, `text.py` | Deterministic corpus (30 docs, 145 cases), chunking, indexes, retrieval, generator | done |
| `config/registry.py` | Dynamic `ParameterDefinition`s, validation, declarative (exportable) + Python constraints, dependency/cycle checks, `extend`/`subset`, definition import/export, re-index detection | done (13 built-in params + operator-defined custom params) |
| `config/validation.py`, `config/io.py`, `config/catalog.py` | Capability/dependency/re-index-aware configuration report; safe JSON/YAML I/O (no aliases/tags, size-limited); catalogue of spec parameters no built-in registry models | done |
| `config/snapshot.py` | Frozen `ConfigSnapshot` (id, version, values, sha256, parent, description), JSON/YAML | done |
| `datasets/model.py` | `TestCase`, `DatasetVersion`, partition isolation, `quality_report` | done |
| `evaluation/metrics.py` | Pure metric functions (Recall/Precision@K, MRR, NDCG, hit rate, context precision/recall, percentiles) | done |
| `evaluation/metadata.py` | Evaluator/metric registry metadata for the API (versions, label needs, direction, determinism, optional RAGAS availability) | done |
| `evaluation/evaluators.py` | Versioned evaluators + registry, claim-level hallucination, citation, cost, latency, `METRIC_CATALOG` | done |
| `evaluation/aggregate.py` | Means, P50/P95/P99, cost per (successful) answer, sample sizes | done |
| `experiments/runner.py` | Run one config over cases: retries, partial failure, per-run cost cap | done |
| `optimization/budget.py` | `Budget` (needs a hard limit), `BudgetTracker`, stop reasons | done |
| `optimization/objectives.py` | Objectives, min-max normalisation, constraints, `quality_first / cost_efficiency / balanced` | done |
| `optimization/search_space.py` | Ranges/choices over the registry, grid enumeration + explosion guard | done |
| `optimization/engine.py` | `OptimizationEngine` interface; `OptunaEngine` (random, TPE, NSGA-II), `GridEngine` | done |
| `analytics/pareto.py`, `comparison.py`, `verdict.py` | Pareto front, paired bootstrap CIs, regression detection, honest verdict | done |
| `service.py` | Orchestration: baseline -> loop -> validation -> single holdout -> report -> gated export | done |
| `persistence/` | SQLAlchemy models, `Database`, `Repository`, immutability guards; `catalog_models.py` / `catalog_repo.py` / `metadata.py` for the catalog tables (Alembic-ready, no migrations) | done (SQLite) |
| `catalog/` | Transport-agnostic services: `ConnectorService`, `ParameterService`, `ConfigurationService`, `SearchSpaceService`, `DatasetService`, `BaselineService`, pagination, domain errors, container | done |
| `api/app.py`, `api/routers/` | FastAPI app, structured errors, optional API key, body-size cap; routers for applications, configurations, search spaces, datasets, evaluators/baselines/audit | done |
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

## 6. API surface

Milestone-1 endpoints (unchanged): `GET /health`, `GET /api/application/capabilities`,
`POST /api/evaluations/baseline`, `GET /api/evaluations[/{id}]`, `POST /api/optimization/start`
(synchronous, capped at 200 trials), `GET /api/optimization/{id}[/trials|/best-trials|/pareto-frontier|/comparison]`,
`GET /api/reports/{id}`, `POST /api/optimization/{id}/export` (needs `approved_by` and a holdout
evaluation; returns the configuration, applies nothing).

Phases 2-4 (all under the optional `X-API-Key`; list endpoints return
`{"total","limit","offset","sort","order","items"}` with `limit` 1-200, a whitelisted `sort`, and
`order=asc|desc`; an unknown sort key is `422 invalid_sort` listing the allowed keys):

| Area | Endpoints |
|---|---|
| Connectors / applications | `GET /api/connectors/types`, `POST /api/connectors/validate`, `GET/POST /api/applications`, `GET/PUT/DELETE /api/applications/{id}`, `POST /api/applications/{id}/test-connection`, `GET /api/applications/{id}/capabilities?live=`, `POST /api/applications/{id}/preview-request`, `GET /api/applications/{id}/baseline` |
| Parameters | `GET/POST /api/configurations/parameters`, `GET/PUT/DELETE /api/configurations/parameters/{id}` (custom only), `GET/POST /api/configurations/constraints`, `DELETE .../constraints/{id}`, `GET /api/configurations/registry/export`, `POST /api/configurations/registry/import` |
| Configurations | `POST /api/configurations/validate`, `GET/POST /api/configurations`, `GET/PATCH /api/configurations/{id}`, `GET .../{id}/history`, `POST .../{id}/versions`, `GET .../{id}/diff/{other}`, `GET .../{id}/export`, `POST /api/configurations/import` |
| Search spaces | `GET/POST /api/search-spaces`, `POST .../validate`, `POST .../import`, `GET/PUT/DELETE .../{id}`, `GET .../{id}/versions`, `GET .../{id}/export` |
| Datasets | `GET/POST /api/datasets`, `POST .../import`, `GET/PATCH/DELETE .../{id}`, `GET/POST .../{id}/versions`, `GET .../{id}/statistics`, `GET .../{id}/quality`, `GET .../{id}/cases[/{case}]`, `POST .../{id}/duplicate`, `GET .../{id}/export` |
| Evaluation | `GET /api/evaluators[/{id}]`, `GET /api/metrics[/{name}]`, `POST/GET /api/baselines`, `GET /api/baselines/{id}`, `GET /api/audit` |

Errors: `{"error": {"code", "message", "details"?}}` for every status (validation 422, auth 401,
protected holdout 403, not found 404, conflicts/leakage/in-use/read-only 409, oversized body 413,
unreachable application 502, unexpected 500 with a generic message). Request bodies reject unknown
fields. **Contract change vs milestone 1:** `GET /api/configurations/parameters` now returns the
paginated envelope (it used to return a bare list) and `POST /api/configurations/validate` returns
the richer report (the old `valid` / `errors` / `requires_reindex` keys are still present).

## 7. Persistence and PostgreSQL

Local default: SQLite (`./data/ragoptima.db`). Models use only portable types (`JSON`, `String`,
`Float`, `Boolean`, `DateTime`) with UUID string keys and foreign keys, so the same models are
intended to run on PostgreSQL (`postgresql+psycopg://...`) with `JSON` -> `JSONB`.

Catalog tables (`persistence/catalog_models.py`, ten tables): `applications`, `custom_parameters`,
`custom_constraints`, `configuration_meta`, `search_spaces` + `search_space_versions`, `datasets` +
`dataset_version_links`, `audit_events`, `evaluation_meta`. Boundaries:

- They share `Base.metadata` with the experiment tables; `persistence.metadata.import_all_models()` /
  `target_metadata` is the single entry point for schema tooling. Constraint and index names are
  explicit. A test runs Alembic's `compare_metadata` against a `create_all` database and asserts no
  drift. **No migration scripts are included** - infrastructure owns Alembic; until then
  `Database.create_all()` creates the tables (and does not alter existing ones).
- Existing tables are untouched. Snapshot/evaluation/study metadata that needed new columns lives in
  side tables (`configuration_meta`, `evaluation_meta`) instead of altering `config_snapshots` /
  `evaluations`.
- Immutability (ORM guards): config snapshots, dataset content rows, trials, evaluations (existing);
  search-space versions and dataset version links cannot be updated; audit events can be neither
  updated nor deleted. A search space / dataset delete removes its own version links explicitly.
  Dataset *content* rows are never deleted, so studies stay reproducible.

**Not verified:** no PostgreSQL driver is pinned, no PostgreSQL run was made. Treat it as a documented
target, not a tested one.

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

## 9. Connectors and their security model

A black-box connector is *data* (`connectors/spec.py`, strict pydantic, unknown fields rejected): the
URL, where to put the question and each tunable parameter (body path / query / header, optional
`value_map`, mode `per_request | reindex | infrastructure`), which response fields hold the answer,
documents (`id/chunk/text/score` paths), citations, abstention, latency, token usage and extra
metadata, plus auth, timeouts, retries and size limits. There is no code hook, templating language,
`eval` or script; paths use a tiny grammar (`a.b[0].c`, `[*]`, `['key']`) that is parsed, never
executed. Full reference: [docs/CONNECTORS.md](docs/CONNECTORS.md).

**SSRF defences** (`connectors/ssrf.py`, `connectors/http.py`; policy is server configuration that a
connector cannot loosen):

- https only unless the operator allows http; no credentials in URLs; ports/hosts allow-lists.
- The host is resolved by the server and *every* address must be public: loopback, RFC 1918, CGNAT,
  link-local, multicast, reserved, unspecified and cloud-metadata addresses are refused (also when
  reached via numeric tricks `2130706433` / `0x7f000001` / `127.1`, IPv4-mapped / NAT64 / 6to4 IPv6,
  or mixed DNS answers). `allow_private_networks` re-allows private ranges only - link-local and
  metadata stay blocked; `trusted_internal_hosts` exempts named hosts from the private check only.
- The connection goes to the *validated IP* (Host header and TLS SNI/verification keep the name), and
  the check is repeated for every request, so DNS rebinding between check and use cannot redirect it.
- Redirects are never followed; environment proxies are ignored; compressed responses are refused;
  request body, response body and document counts are capped; a total deadline bounds slow-drip
  responses; retries are bounded with capped backoff and capped `Retry-After`.
- Secrets are references (`env:NAME`), resolved just-in-time, scrubbed from error messages, never
  stored or returned. Static headers that look like credentials are rejected.

**Honesty rules.** Only mapped parameters are tunable; everything else is listed in
`Capabilities.unsupported_parameters` with a reason, and `apply_configuration` / search-space and
configuration validation *raise* instead of ignoring them. `infrastructure` parameters are reported
but never tuned. `reindex` parameters are flagged, not triggered. Optional capability discovery can
only narrow what the definition declares. Latency is the application's own number when the response
maps one, otherwise client-measured and labelled `client_measured`; missing token usage is flagged
(`token_usage_reported=false`). The "baseline configuration" of a black box is *declared* (or read
via discovery) - RAGOptima cannot verify what the application actually runs.

**LangChain / LlamaIndex** adapters wrap a factory `config -> Runnable | query engine` registered
by the *operator* at start-up (`BuildContext.extension_factories`); the API can only reference a
registered factory by name, never supply or import code. Frameworks are imported lazily; without the
extra the adapter raises `ExtensionNotAvailableError` with `pip install 'ragoptima[langchain]'`.

## 10. Datasets, versions and leakage

Details and formats: [docs/DATASETS.md](docs/DATASETS.md). Summary: datasets are metadata over
immutable, content-hashed `DatasetVersion`s (every edit creates version N+1; study results keep
pointing at the content they ran on). Import: CSV/JSON/JSONL with row-level errors (atomic by
default, `on_error=skip` optional). Auto-partitioning is deterministic, stratified and keeps
duplicate questions and `group_key` groups together by construction. Leakage rules: exact duplicates
across partitions are always rejected; near-duplicates (token Jaccard >= 0.9, heuristic) warn or
reject by policy; with a `group_key`, straddling groups are rejected. Holdout case content is never
listed/read/exported without `reveal_holdout=true` + a written reason, and every reveal is audited.
Baselines refuse the holdout partition entirely.

## 11. Not built (be aware)

- **Frontend** (Next.js dashboard, all 11 pages): not started.
- **Celery / Redis / background workers**, pause/resume/cancel *API* endpoints, parallel
  trials: not built. Optimization via the API is synchronous; execution is sequential.
  (`OptimizationService.cancel()` exists and is tested at service level only.)
- **OpenAI/Azure/HF providers, DSPy prompt optimization, live-LLM demo:** not built. (The black-box
  HTTP, LangChain and LlamaIndex adapters exist - section 9 - but optimization runs through the API
  still only drive the bundled simulated app; connectors are used for connection tests, previews,
  capability discovery, configuration/search-space validation and **baseline evaluations**. Wiring
  `POST /api/optimization/start` to a registered application + stored dataset is Phase 5.)
- **Evaluators:** an opt-in LLM-as-judge evaluator exists (section 8, RAGAS-based) but is not
  wired into the demo/API/search loop by default; no semantic-similarity metric, judge
  calibration, human review or evaluator-disagreement reporting.
- **Registry coverage:** 13 built-in parameters of the spec's ~40 (operators can add custom
  parameters/constraints through the API; the rest are listed as unsupported). Custom constraints are
  declarative only (`lt/le/gt/ge/eq/ne` with `when` conditions). Parameter "usage" for delete/update
  protection counts snapshots that hold a non-default value.
- **Analytics:** no parameter-importance / sensitivity / SHAP module, no recommendation engine,
  no plots.
- **Security/governance:** no RBAC/tenants/orgs, rate limiting, PII redaction, encrypted secret
  storage (connectors only hold `env:` references), per-user audit identity (the audit trail records
  holdout reveals, repartitions and deletions but not *who* - there are no users yet). The SSRF guard
  is application-level; keep network-level egress filtering in production. Request body size is
  capped via `Content-Length` only (chunked uploads are not capped).
- **Database:** no Alembic migrations, most of the spec's ~50 tables absent (twenty tables exist).
- **Observability:** standard `logging` only (no OpenTelemetry), no GitHub Actions.
- **Docs:** README, ARCHITECTURE, IMPLEMENTATION_PLAN, `docs/CONNECTORS.md`, `docs/DATASETS.md` (no
  separate API/DEVELOPMENT/SECURITY guides).
- **Datasets:** no synthetic-dataset generation from user documents, no human review workflow, no
  PII scan; near-duplicate detection is a lexical heuristic (skipped above 5,000 cases); imports are
  in-memory (10 MiB / 20,000 rows); no multipart upload (content is sent in the JSON body).
- Docker artefacts were written but **not built or run** in this environment.
