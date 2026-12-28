# RAGOptima

Autonomous RAG optimization, evaluation and experimentation platform.
**This repository holds milestone 1 (the backend optimization tracer bullet) plus phases 2-4:
the connector framework, configuration / search-space APIs and dataset management.** It runs real
experiments against a *simulated* legal-document RAG, optimizes its configuration with
random / grid / Optuna TPE / NSGA-II search, and validates the winner once on an untouched
holdout set. No paid API or network access is needed.

> **All demo numbers are SIMULATED** (synthetic corpus, simulated retrieval/generation, latency
> and cost). They are not production measurements. See [ARCHITECTURE.md](ARCHITECTURE.md) for
> what is and is not built (no frontend, Celery/Redis, optimization runs against registered
> applications, ...) and
> [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for the roadmap.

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
capped at 200 trials. Multi-objective example (NSGA-II): send `"algorithm":"nsga2","mode":null`
and an `"objectives"` object with at least two objectives.

## Catalog API (phases 2-4)

Beyond the demo, the API manages applications (connectors), parameters, configurations, search
spaces, datasets, evaluator metadata and baselines. List endpoints share
`?limit=&offset=&sort=&order=` plus per-resource filters, and every error is
`{"error": {"code", "message", "details"?}}`. Interactive reference: `/docs`.

```bash
# register a black-box HTTP RAG application (declarative mapping, secrets as env:NAME references)
curl -X POST localhost:8000/api/applications -H 'content-type: application/json' -d @contracts-rag.json
curl -X POST localhost:8000/api/applications/$APP/test-connection -d '{"query":"What is the notice period?"}' \
     -H 'content-type: application/json'
curl localhost:8000/api/applications/$APP/capabilities?live=true      # supported / unsupported / re-index

# parameters, validation, search spaces (JSON/YAML import/export)
curl 'localhost:8000/api/configurations/parameters?category=retrieval&sort=id'
curl -X POST localhost:8000/api/configurations/validate -H 'content-type: application/json' \
     -d '{"values":{"chunk_size":600,"top_k":8},"application_id":"'$APP'"}'
curl localhost:8000/api/search-spaces                                  # includes the seeded demo space
curl 'localhost:8000/api/search-spaces/$ID/export?format=yaml&raw=true'

# datasets: import (csv|json|jsonl), auto-partition, versions, quality, holdout-safe listing
curl -X POST localhost:8000/api/datasets/import -H 'content-type: application/json' \
     -d '{"name":"contracts-v1","format":"csv","content":"question,answer,category\n..."}'
curl localhost:8000/api/datasets/$DS/quality
curl 'localhost:8000/api/datasets/$DS/cases?partition=holdout'           # 403 unless reveal_holdout + reason

# evaluator registry and baselines (train/validation only; holdout is refused)
curl localhost:8000/api/evaluators
curl -X POST localhost:8000/api/baselines -H 'content-type: application/json' \
     -d '{"application_id":"'$APP'","dataset_id":"'$DS'","max_cases":50}'
```

Connector definition reference and security model: [docs/CONNECTORS.md](docs/CONNECTORS.md); dataset
formats, partitioning and leakage rules: [docs/DATASETS.md](docs/DATASETS.md). Outbound requests are
https-only and SSRF-guarded by default; to let a connector reach a private/local service the *operator*
must opt in (`ragoptima serve --egress-allow-private --egress-allow-http`, or `Settings.egress_*`).
Optional adapters: `pip install 'ragoptima[langchain]'` / `'ragoptima[llamaindex]'`.

## Tests

```bash
python -m pytest                                   # full suite (integration tests run real studies; see ARCHITECTURE.md)
python -m pytest tests/test_connector_*.py tests/test_blackbox_adapter.py   # connectors (real local HTTP server)
python -m pytest tests/test_api_applications.py tests/test_api_configurations.py \
       tests/test_api_search_spaces.py tests/test_api_datasets.py tests/test_api_evaluation.py   # catalog API
ruff check . && mypy src
python -m pytest tests/test_metrics.py tests/test_config.py   # fast unit slices
python -m pytest --cov=ragoptima --cov-report=term-missing
```

## Docker (written, not verified in the development environment)

```bash
docker compose up --build             # API on :8000 with a SQLite volume
docker compose --profile demo run --rm demo
```

The `postgres` profile only starts a database; the app image has no PostgreSQL driver and
there are no Alembic migrations yet (see ARCHITECTURE.md "Persistence").

## Persistence

SQLite by default (`sqlite:///./data/ragoptima.db`; Optuna studies in `data/optuna/`). The
SQLAlchemy models use portable types so PostgreSQL is the intended production target, but that
is **untested**.

## Optional: LLM-judge evaluator (RAGAS)

An opt-in `RagasEvaluator` (`pip install ragoptima[ragas]`) scores `ragas_faithfulness`,
`ragas_answer_relevancy` and `ragas_context_precision` via [RAGAS](https://github.com/explodinggradients/ragas),
using a local Ollama model by default (`ollama pull llama3.2` + `ollama pull nomic-embed-text`).
It is **not** used by `ragoptima demo`/`ragoptima serve` and is not fully deterministic, so it's
meant for scoring a handful of finalist configurations, not a full search loop. See
ARCHITECTURE.md section 8 for details and caveats.

## Layout

```
src/ragoptima/  adapters/ (+extensions/) connectors/ config/ datasets/ evaluation/ experiments/
                optimization/ persistence/ analytics/ synthetic/ catalog/ api/ (+routers/)
                service.py cli.py demo.py
tests/          one file per TDD slice (see IMPLEMENTATION_PLAN.md)
```

## Known limitations

Frontend, Celery/Redis workers, parallel trials, pause/resume/cancel endpoints, optimization
studies against *registered* applications/datasets (connectors currently serve connection tests,
previews, validation and baselines), LLM-judge evaluators in the API loop, parameter-importance and
recommendation modules, RBAC/rate limiting, encrypted secret storage, Alembic migrations and
OpenTelemetry are **not implemented**. In the simulation, "small chunks improve context
precision" and "hybrid beats dense on recall" do not reproduce (documented in ARCHITECTURE.md).
