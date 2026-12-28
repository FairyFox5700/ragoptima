# Development guide

How to set up, test, migrate and ship RAGOptima. For *what* the system is see
[ARCHITECTURE.md](../ARCHITECTURE.md); for run-time settings see
[CONFIGURATION_GUIDE.md](CONFIGURATION_GUIDE.md).

## 1. Setup

Python **3.12+**. The pinned lockfiles are compiled with [uv](https://docs.astral.sh/uv/):

```bash
uv venv --python 3.12 .venv
uv pip sync --python .venv/bin/python requirements-dev.txt
uv pip install --python .venv/bin/python --no-deps -e .   # installs the `ragoptima` command
# without uv: python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/pip install --no-deps -e .
```

Changing dependencies: edit `requirements.in` (runtime) or `requirements-dev.in`, then
`uv pip compile requirements.in --python-version 3.12 -o requirements.txt` (and the `-dev`
pair). CI runs `pip-audit` against the pinned runtime lockfile.

`requirements-dev.txt` includes `pgserver` (a real PostgreSQL 16 server bundled in a wheel) and
`redislite` (a real `redis-server`). The integration tests start them on private ports/sockets,
so **no Docker, no system packages and no external services are needed to test the whole
platform**. If a wheel is unavailable for your OS the corresponding tests skip themselves.

## 2. Repository map

```
src/ragoptima/
  api/            app.py (milestone-1 endpoints) · platform.py (jobs, auth, audit, health, middleware)
  orchestration/  jobs.py (state machine + store) · executor.py · backends.py · manager.py
                  runtime.py (composition root) · celery_app.py
  security/       auth.py · rbac.py · tenancy.py · ratelimit.py · secrets.py · audit.py · pii.py
  observability/  telemetry.py (OpenTelemetry) · logs.py (structured logging)
  persistence/    db.py · models.py · platform_models.py · repository.py · migrate.py
                  migrations/ (Alembic env + versions/)
  settings.py     PlatformSettings: every RAGOPTIMA_* variable
  cli.py, cli_platform.py   ragoptima demo|serve|worker|beat|db|keys|secrets|jobs|retention
  ... optimization / evaluation / experiments / datasets / adapters / synthetic (see ARCHITECTURE)
tests/            one file per slice; fakes.py = scriptable service + fake clock
scripts/          smoke_stack.py · local_stack.py · bench_platform.py
deploy/           compose-spec schema (validation), postgres-init/
.github/          workflows (ci.yml, security.yml), dependabot.yml
```

## 3. Quality gates (what CI runs)

```bash
ruff check .                 # lint (E,F,I,UP,B); tests have a small per-file ignore list
mypy src                     # strict
pytest                       # whole suite; see timing below
pytest -m "not integration"  # skip tests that start PostgreSQL/Redis/subprocess stacks
pytest --cov=ragoptima --cov-report=term-missing
bandit -q -r src -ll         # security static analysis
pip-audit -r requirements.txt --no-deps --disable-pip
```

```mermaid
flowchart LR
    PR[Push / PR] --> L[lint<br/>ruff + mypy --strict]
    PR --> M[migrations<br/>SQLite + PG16 service<br/>upgrade / drift / downgrade]
    PR --> T[tests + coverage<br/>incl. PG / Redis / Celery integration]
    PR --> S[stack-smoke<br/>PG + Redis containers<br/>API + worker + beat]
    PR --> D[docker<br/>build · compose config · stack up · smoke]
    PR --> F[frontend<br/>runs only if frontend/package.json exists]
    PR --> SEC[security.yml<br/>pip-audit · bandit · dependency-review<br/>Trivy · gitleaks · CodeQL]
```

### Test layout and timing

| Group | Files | Needs | Typical time |
|---|---|---|---|
| Algorithms, metrics, config, datasets (milestone 1) | `test_metrics/config/datasets/search_space/objectives/budget/engines/...` | nothing | minutes (real Optuna studies) |
| Orchestration reliability (fakes) | `test_orchestration.py` | nothing | ~15 s |
| Orchestration against the real service | `test_orchestration_real.py` | nothing | ~50 s |
| Security foundations | `test_security.py` | nothing | ~15 s |
| Platform HTTP surface | `test_platform_api.py` | nothing | ~10 s |
| Migrations | `test_migrations.py` | nothing (SQLite) | ~5 s |
| PostgreSQL integration | `test_integration_postgres.py` | `pgserver` | ~15 s |
| Celery + real Redis | `test_celery_integration.py` | `redislite` | ~30 s |
| Full topology, SIGKILL recovery | `test_full_stack_e2e.py` | `pgserver`+`redislite` | ~50 s |
| Compose/Dockerfile static checks | `test_compose.py` | nothing | ~1 s |

### Fakes and why

`tests/fakes.py` provides `FakeService` (a scriptable stand-in for `OptimizationService` that
checkpoints into a shared `FakeWorld`, can crash at trial N, simulate `SIGKILL` via a
`BaseException`, or raise permanent errors) and `FakeClock`. They make reliability behaviour
(retry, pause/resume, lease expiry, recovery) deterministic and fast. The same behaviours are
re-verified against the real service (`test_orchestration_real.py`) and a real multi-process
topology (`test_full_stack_e2e.py`), so the fakes are not the only evidence.

## 4. Database migrations (Alembic)

Migrations ship **inside the package** (`src/ragoptima/persistence/migrations/`), so the image
needs no `alembic.ini`:

```bash
ragoptima db upgrade            # to head (compose runs this as the one-shot `migrate` service)
ragoptima db current            # current=0002 head=0002
ragoptima db check              # exit 1 if not at head or the schema drifts from the models
ragoptima db downgrade 0001
ragoptima db stamp 0001         # adopt a milestone-1 database that was built with create_all
```

Workflow for a model change:

1. Edit `persistence/models.py` or `platform_models.py`.
2. Add a revision file `versions/000N_<slug>.py` (hand-written or from
   `alembic revision --autogenerate`; review it - SQLite needs batch mode, which `env.py`
   enables automatically).
3. `pytest tests/test_migrations.py` - `test_upgrade_creates_exactly_the_orm_schema_with_no_drift`
   **fails until the migration matches the models**, and the PostgreSQL tests repeat the
   check on a real server.

`create_all` is still used for SQLite dev/test databases (`make_service(create_schema=None)`:
true for SQLite, false for everything else). Production schemas are created only by Alembic.
`/health/ready` reports `behind: <rev> != <head>` and returns 503 when a managed database is
not at head.

**After merging the sibling branches** (connectors/datasets, analytics, frontend): any new tables
need their own revision; the drift test will fail the merge build until they have one.

## 5. Running the stack locally

```bash
# 1. zero-dependency: SQLite + synchronous execution (milestone-1 behaviour)
ragoptima serve --data-dir ./data

# 2. background jobs without Redis: in-process thread pool
RAGOPTIMA_EXECUTION_BACKEND=thread ragoptima serve

# 3. the production topology as local processes (PostgreSQL 16 + Redis from the dev wheels):
python scripts/local_stack.py          # migrate, serve, worker, beat, run scripts/smoke_stack.py

# 4. Docker (see section 6)
cp .env.stack.example .env.stack       # replace every CHANGE_ME
docker compose --profile stack up --build -d
python scripts/smoke_stack.py --base-url http://localhost:8000 --admin-key "<bootstrap key>"
```

Bootstrap the first API key without an existing key: `ragoptima keys create --tenant default
--name first-admin --role admin` (prints the key once).

### Debugging a job

```bash
ragoptima jobs list --status running
ragoptima jobs recover                     # reclaim jobs whose worker stopped heart-beating
curl -H "X-API-Key: $KEY" localhost:8000/api/jobs/$ID        # status, progress, attempt, error
curl -H "X-API-Key: $KEY" "localhost:8000/api/audit/events?resource_id=$ID"
```

Logs are structured when `RAGOPTIMA_LOG_JSON=true` and carry `request_id`; set
`RAGOPTIMA_OTEL_CONSOLE_EXPORTER=true` to print spans locally.

## 6. Docker verification status

`Dockerfile` and `docker-compose.yml` were **not built or run** in the development environment
(no Docker daemon available). What *was* verified:

- compose file validates against the official compose-spec JSON schema, profile/health-check/
  ordering/secret-handling invariants are asserted in `tests/test_compose.py`;
- `.env.stack.example` maps onto real settings and is refused at start-up while placeholders remain;
- the **same topology** the compose `stack` profile describes (PostgreSQL 16 → `db upgrade` →
  API + Celery worker + beat on Redis, with auth) was run as local processes via
  `scripts/local_stack.py` and `tests/test_full_stack_e2e.py`, including a `SIGKILL` of the worker;
- GitHub Actions workflows pass `actionlint`.

Not verified: the image build, container health checks as Docker evaluates them,
`docker compose up --wait` semantics for the one-shot `migrate` service, the `cap_drop: ALL`
hardening on the app containers, and resource limits. The CI `docker` job exists to cover that
on the first push; treat a failure there as expected-to-be-possible, not as a regression.

## 7. Conventions

- New endpoints: mutations default to the `run` permission and tenant-scoped path parameters
  (`study_id`, `evaluation_id`, `job_id`) are checked automatically (see SECURITY.md); add a rule
  to `security/rbac.py` only to *tighten* (`manage`, `approve`).
- Never store a credential in `config_json` or log it: use `ConnectionSettingsStore`
  (encrypted) and keep field *names* (not values) in audit details.
- Long-running work belongs in a job (`JobManager.submit`), never in a request handler.
  The synchronous `POST /api/optimization/start` is the deliberate, capped local fallback.
- Every reliability claim needs a test that can fail: scripted fakes for the logic, a real
  PostgreSQL/Redis run for the infrastructure behaviour.
