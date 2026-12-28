# RAGOptima

Autonomous RAG optimization, evaluation and experimentation platform.
**This repository holds the backend optimization core (milestone 1) plus the platform layer
around it**: background experiment orchestration (Celery + Redis, with a synchronous local
fallback), Alembic migrations for PostgreSQL and SQLite, API-key auth / RBAC / tenant
isolation, rate limiting, encrypted connection settings, a tamper-evident audit trail,
PII-redaction and retention seams, OpenTelemetry, health/readiness probes, Docker Compose and
CI. It runs real experiments against a *simulated* legal-document RAG, optimizes its
configuration with random / grid / Optuna TPE / NSGA-II search, and validates the winner once
on an untouched holdout set. No paid API or network access is needed.

> **All demo numbers are SIMULATED** (synthetic corpus, simulated retrieval/generation, latency
> and cost). They are not production measurements. See [ARCHITECTURE.md](ARCHITECTURE.md) for
> what is and is not built and [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for the roadmap.

## Documentation

| Guide | Contents |
|---|---|
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | setup, tests, migrations, local stack, CI, Docker verification status |
| [docs/API.md](docs/API.md) | endpoint reference, job state machine, error shape, examples |
| [docs/CONFIGURATION_GUIDE.md](docs/CONFIGURATION_GUIDE.md) | every `RAGOPTIMA_*` variable, deployment profiles, compose, retention |
| [docs/OPTIMIZATION_GUIDE.md](docs/OPTIMIZATION_GUIDE.md) | algorithms, budgets, objectives, pause/resume semantics |
| [docs/EVALUATION_GUIDE.md](docs/EVALUATION_GUIDE.md) | metrics, partitions, verdicts, evaluator limits |
| [docs/CONNECTOR_GUIDE.md](docs/CONNECTOR_GUIDE.md) | the `RAGAdapter` contract, encrypted credentials, untested integrations |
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

### Background experiments (production path)

```bash
# single process, no Redis:   RAGOPTIMA_EXECUTION_BACKEND=thread ragoptima serve
# full topology:              docker compose --profile stack up   (see below)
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

## Tests

```bash
python -m pytest                                   # full suite (many minutes: integration tests run real studies, PostgreSQL and Redis)
python -m pytest -m "not integration"              # skip tests that start PostgreSQL/Redis/process stacks
python -m pytest tests/test_metrics.py tests/test_config.py   # fast unit slices
python -m pytest --cov=ragoptima --cov-report=term-missing
ruff check . && mypy src                           # lint + strict types (CI runs both)
```

## Docker (statically validated; not built or run in the development environment)

```bash
docker compose up --build                       # local: API on 127.0.0.1:8000, SQLite, no auth
docker compose --profile demo run --rm demo     # CLI demo
cp .env.stack.example .env.stack                # replace every CHANGE_ME
docker compose --profile stack up --build -d    # PostgreSQL + Redis + migrate + API + worker + beat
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
and migrations drift). Optuna storage for multi-worker deployments is a *separate* PostgreSQL
database (`RAGOPTIMA_OPTUNA_STORAGE_URL`). Existing milestone-1 SQLite files can be adopted with
`ragoptima db stamp 0001 && ragoptima db upgrade`.

## Optional: LLM-judge evaluator (RAGAS)

An opt-in `RagasEvaluator` (`pip install ragoptima[ragas]`) scores `ragas_faithfulness`,
`ragas_answer_relevancy` and `ragas_context_precision` via [RAGAS](https://github.com/explodinggradients/ragas),
using a local Ollama model by default (`ollama pull llama3.2` + `ollama pull nomic-embed-text`).
It is **not** used by `ragoptima demo`/`ragoptima serve` and is not fully deterministic, so it's
meant for scoring a handful of finalist configurations, not a full search loop. See
ARCHITECTURE.md section 8 for details and caveats.

## Layout

```
src/ragoptima/  adapters/ config/ datasets/ evaluation/ experiments/ optimization/
                persistence/ (+migrations/) analytics/ synthetic/ api/ (app, platform)
                orchestration/ security/ observability/  service.py cli.py demo.py settings.py
tests/          one file per TDD slice (see IMPLEMENTATION_PLAN.md) + platform/integration tests
scripts/        smoke_stack.py  local_stack.py  bench_platform.py
docs/           guides (see Documentation above)     .github/  CI + security workflows
```

## Known limitations

Frontend, parallel trials within a study, black-box/LangChain/LlamaIndex adapters and SSRF
protection (no outbound connectors exist), SSO/OIDC, parameter-importance and recommendation
modules, and a default-on LLM judge are **not implemented**; Docker artefacts are not run. Grid
searches cannot be paused/resumed (no checkpoint). Pause/cancel are cooperative at trial
boundaries. Audit-chain verification detects tampering by anyone who cannot rewrite the whole
chain, not by a database superuser. In the simulation, "small chunks improve context precision"
and "hybrid beats dense on recall" do not reproduce (documented in ARCHITECTURE.md).
