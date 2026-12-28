# RAGOptima

Autonomous RAG optimization, evaluation and experimentation platform.
**This repository holds milestone 1: the backend optimization tracer bullet.** It runs real
experiments against a *simulated* legal-document RAG, optimizes its configuration with
random / grid / Optuna TPE / NSGA-II search, and validates the winner once on an untouched
holdout set. No paid API or network access is needed.

> **All demo numbers are SIMULATED** (synthetic corpus, simulated retrieval/generation, latency
> and cost). They are not production measurements. See [ARCHITECTURE.md](ARCHITECTURE.md) for
> what is and is not built (no frontend, Celery/Redis, LangChain/LlamaIndex adapters, ...) and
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

Analytics on a stored study (importance, sensitivity, correlations, interactions, trade-offs,
grounded non-causal recommendations; `docs/analytics_output_sample.txt` is real output):

```bash
ragoptima analyze latest --kind all --data-dir ./data      # or a study id; --kind recommendations
```

Other options: `--algorithm random|grid|tpe|nsga2`, `--mode quality_first|cost_efficiency|balanced`,
`--max-seconds`, `--max-cost`, `--patience`, `--max-failures` (stop after N consecutive failed
trials), `--quiet`. Exit code 0 = improvement found,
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

# analytics (train-partition trials only; stored, served from storage when repeated)
curl http://127.0.0.1:8000/api/optimization/$ID/parameter-importance
curl http://127.0.0.1:8000/api/optimization/$ID/recommendations
curl "http://127.0.0.1:8000/api/optimization/$ID/sensitivity?target=cost_per_query"
curl -X POST http://127.0.0.1:8000/api/reports/$ID/analytics      # full stored report
curl -X POST http://127.0.0.1:8000/api/comparisons -H 'content-type: application/json' \
     -d '{"baseline_evaluation_id":"...","candidate_evaluation_id":"...","by_category":true}'
```

`/api/optimization/start` is **synchronous** (the request returns when the study is done) and
capped at 200 trials. Multi-objective example (NSGA-II): send `"algorithm":"nsga2","mode":null`
and an `"objectives"` object with at least two objectives.

## Tests

```bash
python -m pytest                                   # full suite (integration tests run real simulated studies; takes minutes)
python -m pytest tests/test_analytics_*.py tests/test_recommendations.py tests/test_engine_edge_cases.py   # fast analytics/optimizer slices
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
src/ragoptima/  adapters/ config/ datasets/ evaluation/ experiments/ optimization/
                persistence/ analytics/ synthetic/ api/  service.py cli.py demo.py
docs/           ANALYTICS.md (phases 6-7) + captured demo/analytics outputs
tests/          one file per TDD slice (see IMPLEMENTATION_PLAN.md)
```

## Analytics, recommendations and the optimizer interface (phases 6-7)

See [docs/ANALYTICS.md](docs/ANALYTICS.md): hardened resumable optimizer semantics (duplicate /
invalid / partial trials, budget guarantees across restarts, single-use holdout), the
prompt-optimization seam (optional DSPy, honestly unavailable without the extra), parameter
importance / sensitivity / correlations / interactions with minimum-sample and confidence
warnings, paired-bootstrap experiment comparison, Pareto trade-off explanations, a grounded
recommendation engine (every item links to supporting trial ids; no causal claims) and a
configurable regression detector. Analytics use **train-partition trials only** and never feed
anything back into the optimizer.

## Known limitations

Frontend, Celery/Redis workers, parallel trials, pause/resume/cancel endpoints,
black-box/LangChain/LlamaIndex adapters, a DSPy integration (only the seam exists),
RBAC/rate limiting/SSRF protection, Alembic migrations and
OpenTelemetry are **not implemented**. Importance/recommendation results are associations, not
causal effects, and small studies rarely support parameter-level conclusions. In the simulation, "small chunks improve context
precision" and "hybrid beats dense on recall" do not reproduce (documented in ARCHITECTURE.md).
