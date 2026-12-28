# RAGOptima

Autonomous RAG optimization, evaluation and experimentation platform. The connector, catalog,
analytics, platform and frontend work is merged on `main` (remaining work is listed under
*Known limitations*):

- **Optimization core** - real experiments against a *simulated* legal-document RAG, random /
  grid / Optuna TPE / NSGA-II search, hard budgets, and a single holdout validation of the
  winner.
- **Connectors** - a secure declarative black-box HTTP connector (SSRF guard, retries, size and
  time limits), a native adapter registry, and optional LangChain / LlamaIndex extension
  adapters ([docs/CONNECTORS.md](docs/CONNECTORS.md)).
- **Catalog APIs** - applications, configurations (versions, diff, import/export), search
  spaces, datasets (CSV/JSON/JSONL import, partitioning, leakage checks, versions), evaluator and
  metric catalog, and baselines ([docs/API.md](docs/API.md), [docs/DATASETS.md](docs/DATASETS.md)).
- **Analytics** - parameter importance, sensitivity, correlations, interactions, trade-offs,
  grounded recommendations, experiment comparison, a configurable regression detector and a
  prompt-optimizer seam ([docs/ANALYTICS.md](docs/ANALYTICS.md)).
- **Platform** - background jobs (Celery + Redis, thread pool or inline), Alembic migrations
  (PostgreSQL + SQLite), API-key auth / RBAC / tenant isolation, rate limiting, encrypted
  connection settings, a tamper-evident audit trail, PII-redaction and retention seams,
  OpenTelemetry, health/readiness probes, Docker Compose and CI.
- **Frontend** - a Next.js app with all 11 screens ([docs/FRONTEND.md](docs/FRONTEND.md)). It
  is wired to the milestone-1 endpoints and to the catalog, analytics, background-job and
  registered-target endpoints; only controls without a backend endpoint (recurring schedules, PDF)
  stay "Not yet supported" (see *Known limitations*).

No paid API or network access is needed for the demo.

> **All demo numbers are SIMULATED** (synthetic corpus, simulated retrieval/generation, latency
> and cost). They are not production measurements. See [ARCHITECTURE.md](ARCHITECTURE.md) for
> what is and is not built and [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for status and
> remaining work.

## Documentation

| Guide | Contents |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | component map, design decisions, what is built and what is not |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | per-phase status, evidence, open items |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | setup, tests, migrations, local stack, CI, Docker verification status |
| [docs/API.md](docs/API.md) | endpoint reference (core, catalog, analytics, jobs, admin), job state machine, error shape |
| [docs/CONFIGURATION_GUIDE.md](docs/CONFIGURATION_GUIDE.md) | every `RAGOPTIMA_*` variable, deployment profiles, compose, retention |
| [docs/OPTIMIZATION_GUIDE.md](docs/OPTIMIZATION_GUIDE.md) | algorithms, budgets, objectives, pause/resume semantics |
| [docs/EVALUATION_GUIDE.md](docs/EVALUATION_GUIDE.md) | metrics, partitions, verdicts, evaluator limits |
| [docs/CONNECTORS.md](docs/CONNECTORS.md) | black-box HTTP connector spec, egress policy / SSRF guard, LangChain / LlamaIndex |
| [docs/CONNECTOR_GUIDE.md](docs/CONNECTOR_GUIDE.md) | the `RAGAdapter` contract, encrypted connection settings, untested integrations |
| [docs/DATASETS.md](docs/DATASETS.md) | dataset versions, import/export, partitioning, leakage, holdout protection |
| [docs/ANALYTICS.md](docs/ANALYTICS.md) | importance, sensitivity, recommendations, comparisons, regression detector |
| [docs/FRONTEND.md](docs/FRONTEND.md) | the 11 screens, commands, screen-to-endpoint map, frontend/API gaps |
| [docs/SECURITY.md](docs/SECURITY.md) | threat model, auth/RBAC/tenancy, audit, PII, deployment checklist |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | measured platform benchmarks and how to reproduce them |
| [docs/DEMO.md](docs/DEMO.md) | four demos, including SIGKILL crash recovery |

## Requirements

- Python **3.12+** (developed on 3.12.15)
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- Pinned dependency lockfiles: `requirements.txt` (runtime) and `requirements-dev.txt`
  (runtime + pytest, pytest-cov, ruff, mypy). Key pins: fastapi 0.165.0, pydantic 2.14.4,
  sqlalchemy 2.1.9, optuna 5.1.0, numpy 2.5.5, pytest 9.2.0. Regenerate with
  `uv pip compile requirements.in --python-version 3.12 -o requirements.txt`.

## Setup

```bash
uv venv --python 3.12 .venv
uv pip sync --python .venv/bin/python requirements-dev.txt        # Windows: .venv/Scripts/python.exe
uv pip install --python .venv/bin/python --no-deps -e .           # installs the `ragoptima` command
```

## Run the demo (CLI)

```bash
ragoptima demo --trials 30 --seed 0 --data-dir ./data --json-out ./data/result.json
```

Flow: build the synthetic legal corpus (30 contracts, 145 questions: 87 train / 21 validation /
37 holdout) -> baseline on train -> 30 TPE trials on train (each a full evaluation run) ->
top-3 re-evaluated on validation, winner picked there -> winner and baseline evaluated **once**
on the holdout -> paired bootstrap comparison, regression check, honest verdict -> approved
YAML export (nothing is applied anywhere). Results persist to `./data/ragoptima.db`.

```mermaid
flowchart LR
    A["Build synthetic corpus<br/>30 contracts · 145 questions"] --> B["Split<br/>87 train / 21 validation / 37 holdout"]
    B --> C["Baseline eval<br/>(train)"]
    C --> D["30 TPE trials<br/>(train)"]
    D --> E["Re-evaluate top-3<br/>(validation)<br/>winner picked"]
    E --> F["Evaluate winner + baseline<br/>once on holdout"]
    F --> G["Bootstrap comparison ·<br/>regression check · verdict"]
    G --> H["Approved YAML export<br/>(nothing applied)"]

    classDef holdout fill:#fff4e5,stroke:#d9822b,color:#333;
    class F holdout;
```

Other options: `--algorithm random|grid|tpe|nsga2`, `--mode quality_first|cost_efficiency|balanced`,
`--max-seconds`, `--max-cost`, `--patience`, `--quiet`. Exit code 0 = improvement found,
2 = no improvement, 1 = invalid arguments.

```bash
ragoptima params       # tunable parameters, ranges, re-index flags
ragoptima algorithms
ragoptima analyze latest --kind all --data-dir ./data   # importance / sensitivity / recommendations of a stored study
```

## Run the API

```bash
ragoptima serve --port 8000 --data-dir ./data      # optional: --api-key SECRET
# docs: http://127.0.0.1:8000/docs
curl http://127.0.0.1:8000/health
curl -X POST http://127.0.0.1:8000/api/evaluations/baseline
curl -X POST http://127.0.0.1:8000/api/optimization/start -H 'content-type: application/json' \
     -d '{"algorithm":"tpe","mode":"quality_first","max_trials":20,"seed":0}'
# then, with the returned study_id:
curl http://127.0.0.1:8000/api/optimization/$ID/trials?sort=score\&order=desc\&limit=5
curl http://127.0.0.1:8000/api/optimization/$ID/best-trials
curl http://127.0.0.1:8000/api/optimization/$ID/pareto-frontier
curl http://127.0.0.1:8000/api/optimization/$ID/comparison
curl http://127.0.0.1:8000/api/reports/$ID
curl -X POST http://127.0.0.1:8000/api/optimization/$ID/export \
     -H 'content-type: application/json' -d '{"format":"yaml","approved_by":"your-name"}'
```

`/api/optimization/start` is **synchronous** (the request returns when the study is done) and
capped at 200 trials - the local fallback. Multi-objective example (NSGA-II): send
`"algorithm":"nsga2","mode":null` and an `"objectives"` object with at least two objectives.

### Catalog, connector and analytics APIs

```bash
curl localhost:8000/api/connectors/types                       # synthetic · blackbox_http · langchain · llamaindex
curl localhost:8000/api/applications                           # the built-in `demo` application is read-only
curl -X POST localhost:8000/api/applications/demo/test-connection -H 'content-type: application/json' -d '{}'
curl -X POST localhost:8000/api/datasets/import -H 'content-type: application/json' \
     -d '{"name":"my-qa","format":"csv","content":"question,expected_answer,partition\nWhat is the notice period?,30 days,train\n..."}'
curl localhost:8000/api/datasets/$DS/quality                   # leakage / imbalance / label checks
curl localhost:8000/api/evaluators ; curl localhost:8000/api/metrics
curl localhost:8000/api/optimization/$ID/parameter-importance  # also /sensitivity /correlations /interactions /tradeoffs /recommendations
curl -X POST localhost:8000/api/reports/$ID/analytics          # composed analytics report (train-partition trials only)
curl -X POST localhost:8000/api/comparisons -H 'content-type: application/json' \
     -d '{"baseline_evaluation_id":"…","candidate_evaluation_id":"…"}'
```

Applications, datasets, configurations and search spaces are **catalog records**, owned by the
tenant that created them. Without extra fields a study runs against the built-in simulated
application and dataset. To optimize *your* application, add explicit ids to the request (all
optional, all of your own tenant):

```bash
curl -X POST localhost:8000/api/jobs/optimization -H 'content-type: application/json' \
     -d '{"algorithm":"tpe","max_trials":30,"application_id":"…","dataset_id":"…","dataset_version":1,
          "search_space_id":"…","search_space_version":1}'   # same fields on /api/optimization/start
curl localhost:8000/api/optimization?limit=20                  # your studies, newest first
```

Capabilities and configuration are validated *before* any trial (an unsupported parameter is a
refusal, never silently ignored); the optimizer only sees the train partition, the winner is
chosen on validation and the holdout is evaluated once. Black-box applications run through the
secure connector adapter (see [docs/CONNECTORS.md](docs/CONNECTORS.md) and
[docs/OPTIMIZATION_GUIDE.md](docs/OPTIMIZATION_GUIDE.md)); their credential can live in the
encrypted connection settings (`"secret_ref": "conn:NAME#KEY"`) or in the server environment
(`env:NAME`).

### Background experiments (production path)

```bash
# single process, no Redis:   RAGOPTIMA_EXECUTION_BACKEND=thread ragoptima serve
# full topology:              docker compose --profile stack up postgres redis migrate stack-api worker beat
curl -X POST localhost:8000/api/jobs/optimization -H "X-API-Key: $KEY" -H 'Idempotency-Key: nightly-1' \
     -H 'content-type: application/json' -d '{"algorithm":"tpe","max_trials":50,"seed":0}'
curl localhost:8000/api/jobs/$JOB -H "X-API-Key: $KEY"                    # status + progress
curl -X POST localhost:8000/api/jobs/$JOB/pause -H "X-API-Key: $KEY"      # also /resume, /cancel
```

Jobs are idempotent, concurrency-bounded, retried with backoff, pausable/resumable from a
per-trial checkpoint, and recovered after a worker crash (lease + heartbeat). Execution
backends: `inline` (synchronous, default), `thread`, `celery`. Details: [docs/API.md](docs/API.md),
[docs/OPTIMIZATION_GUIDE.md](docs/OPTIMIZATION_GUIDE.md).

### Operations CLI

```bash
ragoptima db upgrade | current | check | downgrade REV | stamp REV    # Alembic
ragoptima keys create --tenant default --name first-admin --role admin # bootstrap the first API key
ragoptima secrets generate-key | rotate
ragoptima worker | beat                                                # Celery (needs Redis)
ragoptima jobs list | recover        ragoptima retention [--dry-run]
python scripts/local_stack.py       # PostgreSQL + Redis + API + worker + beat locally, then a smoke test
```

## Run the frontend

```bash
ragoptima serve --port 8000 &                     # backend
cd frontend && npm ci && cp .env.example .env.local
npm run dev                                       # http://localhost:3000  (browser -> /backend -> :8000)
npm run verify                                    # lint + typecheck + 240 unit tests + production build
```

Eleven screens: Overview, Applications, Configuration Studio, Dataset Studio, Experiment
Builder, Live Optimization, Experiment Explorer, Comparison Studio, Parameter Insights,
Recommendations, Reports. The default `.env.example` uses a same-origin `/backend` proxy because
`ragoptima serve` sends no CORS headers unless you set `RAGOPTIMA_CORS_ALLOWED_ORIGINS`. With platform auth enabled, enter an API key in the top
bar. Details, the screen-to-endpoint map and the gaps: [docs/FRONTEND.md](docs/FRONTEND.md). The
frontend has no Docker image.

## Tests

```bash
python -m pytest                                   # full suite (30+ minutes: integration tests run real studies, PostgreSQL and Redis)
python -m pytest -m "not integration"              # skip tests that start PostgreSQL/Redis/process stacks
python -m pytest tests/test_metrics.py tests/test_config.py   # fast unit slices
python -m pytest tests/test_integration_all_domains.py tests/test_migrations.py   # cross-domain RBAC/tenancy + schema drift
python -m pytest --cov=ragoptima --cov-report=term-missing
ruff check . && mypy src                           # lint + strict types (CI runs both)
(cd frontend && npm run verify)                    # frontend lint + typecheck + unit tests + build
```

## Docker (statically validated; not built or run in the development environment)

```bash
docker compose up --build                       # local: API on 127.0.0.1:8000, SQLite, no auth
docker compose --profile demo run --rm demo     # CLI demo
cp .env.stack.example .env.stack                # replace every CHANGE_ME
docker compose --profile stack up --build -d postgres redis migrate stack-api worker beat
```

Health checks, `depends_on` ordering (healthy databases, completed migration), a dedicated
Optuna database, a non-evicting authenticated Redis and hardened app containers are declared.
The same topology *was* run as local processes against real PostgreSQL 16 and Redis
(`python scripts/local_stack.py`, `tests/test_full_stack_e2e.py`). See
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) §6 for exactly what is and is not verified.

## Persistence

SQLite by default (`sqlite:///./data/ragoptima.db`; Optuna studies in `data/optuna/`).
**PostgreSQL 16** (psycopg 3 driver in the image) is verified for the schema, migrations, job
claiming under concurrency, the audit chain and full studies; production schemas are managed by
**Alembic** (`ragoptima db upgrade`, migrations ship in the package, a test fails when models
and migrations drift). Revisions: `0001` core (7 tables), `0002` platform (5), `0003` catalog,
analytics and evaluator metadata (12, explicit frozen DDL) = 24 tables, `0004` catalog tenant
ownership (`tenant_id` columns, per-tenant unique names; existing rows become the `default`
tenant's). Optuna storage for multi-worker deployments
is a *separate* PostgreSQL database (`RAGOPTIMA_OPTUNA_STORAGE_URL`). Existing milestone-1 SQLite
files can be adopted with `ragoptima db stamp 0001 && ragoptima db upgrade`.

## Optional: LLM-judge evaluator (RAGAS)

An opt-in `RagasEvaluator` (`pip install ragoptima[ragas]`) scores `ragas_faithfulness`,
`ragas_answer_relevancy` and `ragas_context_precision` via [RAGAS](https://github.com/explodinggradients/ragas),
using a local Ollama model by default (`ollama pull llama3.2` + `ollama pull nomic-embed-text`).
It is **not** used by `ragoptima demo`/`ragoptima serve` and is not fully deterministic, so it's
meant for scoring a handful of finalist configurations, not a full search loop. See
ARCHITECTURE.md section 8 for details and caveats.

## Layout

```
src/ragoptima/  adapters/ (+extensions/) connectors/ config/ catalog/ datasets/ evaluation/
                experiments/ optimization/ analytics/ persistence/ (+migrations/) synthetic/
                api/ (app, platform, routers/) orchestration/ security/ observability/
                service.py cli.py demo.py settings.py
frontend/       Next.js app (11 screens), Vitest unit tests, Playwright e2e
tests/          one file per TDD slice (see IMPLEMENTATION_PLAN.md) + platform/integration tests
scripts/        smoke_stack.py  local_stack.py  bench_platform.py
docs/           guides (see Documentation above)     .github/  CI + security workflows
```

## Known limitations

- **Simulated benchmark.** The only application that runs end to end is the synthetic legal RAG;
  every demo number is simulated. Black-box, LangChain and LlamaIndex connectors were tested
  against a local HTTP server and real `langchain-core` / `llama-index-core` objects, **not** a
  real LLM or vector store; the optional extras (`langchain`, `llamaindex`, `ragas`, DSPy) were
  not live-tested.
- **Registered-application studies were verified against a local HTTP server only** (a real
  black-box connector over HTTP, the secure adapter path, encrypted secrets, the partition
  protocol) - not against a real LLM/vector-store product. Framework adapters (LangChain,
  LlamaIndex) can be targeted too but only in the API process that registered their factories
  (a separate Celery worker has none). A reachable application that reports no token usage has
  an *undefined* cost, so a `max_cost`-only budget is refused.
- **No automatic production mutation.** Exports are approval-gated files; nothing is ever applied.
- **Sequential trials within a study** (concurrency is across jobs). Grid searches cannot be
  paused/resumed. Pause/cancel are cooperative at trial boundaries.
- **Tenancy is application-level.** Every catalog record, study, job and baseline carries its
  tenant; other tenants get 404. The built-in demo records are shared and read-only. A platform
  admin gets no cross-tenant catalog access but sees every tenant's studies in the list
  endpoint. There is no database row-level security and no per-tenant egress allow-list (one
  server-wide policy). Custom parameters/constraints are per tenant.
- **Frontend gaps.** All 11 screens are wired to the catalog, analytics, job and registered-target
  endpoints (Experiment Builder selects application, dataset + version and saved search space + version for
  both synchronous and background runs). Recurring schedules and PDF reports show as "Not yet
  supported" (no endpoint). No progress streaming for synchronous studies, light theme only, no
  frontend Docker image. The mocked Playwright suite is the CI-style gate; a live smoke against the
  current backend is in `frontend/playwright.live-targets.config.ts`.
- **Docker artefacts were never built or run** (no Docker daemon was available); the same topology
  was run as local processes. OTLP export was only tested against in-memory exporters.
- SSO/OIDC, MFA, database row-level security, a default-on LLM judge, and write-time PII redaction
  are not implemented. Audit-chain verification detects tampering by anyone who cannot rewrite
  the whole chain, not by a database superuser.
- In the simulation, "small chunks improve context precision" and "hybrid beats dense on recall"
  do not reproduce (documented in ARCHITECTURE.md).
- The full backend suite (30+ minutes) was not run on the integrated tree at the time of this QA
  pass; see [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for what was.
