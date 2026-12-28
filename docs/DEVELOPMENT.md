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
  api/            app.py (core + analytics endpoints) · routers/ (connectors, configurations, search spaces,
                  datasets, evaluation) · platform.py (jobs, auth, audit, health, middleware)
  connectors/     spec · paths · ssrf · http · blackbox · secrets   (black-box HTTP connector)
  catalog/        applications · configurations · search spaces · datasets · baselines services
  analytics/      importance · sensitivity · correlation · interactions · recommendations · comparison ...
  orchestration/  jobs.py (state machine + store) · executor.py · backends.py · manager.py
                  runtime.py (composition root) · celery_app.py
  security/       auth.py · rbac.py · tenancy.py · ratelimit.py · secrets.py · audit.py · pii.py
  observability/  telemetry.py (OpenTelemetry) · logs.py (structured logging)
  persistence/    db.py · models.py · catalog_models.py · platform_models.py · repository.py ·
                  catalog_repo.py · migrate.py · migrations/ (Alembic env + versions/ 0001-0004)
  settings.py     PlatformSettings: every RAGOPTIMA_* variable
  cli.py, cli_platform.py   ragoptima demo|serve|analyze|params|algorithms|db|keys|secrets|worker|beat|jobs|retention
  ... optimization / evaluation / experiments / datasets / adapters / synthetic (see ARCHITECTURE)
frontend/         Next.js app (11 screens): see docs/FRONTEND.md
tests/            one file per slice; fakes.py = scriptable service + fake clock;
                  test_integration_all_domains.py = RBAC/tenancy across every merged domain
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
    PR --> F[frontend<br/>npm ci · lint · typecheck · unit tests · build · npm audit]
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
| Connectors, catalog, datasets, evaluators, search spaces | `test_connector_*.py`, `test_blackbox_adapter.py`, `test_adapters_registry_extensions.py`, `test_api_applications.py`, `test_api_configurations.py`, `test_api_datasets.py`, `test_api_evaluation.py`, `test_api_search_spaces.py`, `test_catalog_persistence.py`, `test_dataset_domain.py` | nothing (black-box tests start a local HTTP server) | minutes |
| Analytics and recommendations | `test_analytics_*.py`, `test_recommendations.py`, `test_regression_detector.py`, `test_prompt_optimizer.py`, `test_api_analytics.py`, `test_service_analytics.py` | nothing | minutes |
| Cross-domain RBAC + tenancy | `test_integration_all_domains.py` | nothing | ~1 min (runs two real studies) |
| Frontend | `cd frontend && npm run verify` (240 Vitest tests); `npx playwright test` (mocked e2e) | Node >= 20.9 | ~1 min; Playwright not part of CI |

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

**Merged tracks.** The connector/catalog, analytics and platform tables were reconciled in
`0003_integrated_schema.py` (12 tables; two parallel audit tables were kept as
`audit_events` (platform, hash-chained) and `catalog_audit_events` (catalog)). `0003` is frozen
explicit DDL - it does not import the ORM models (`test_revision_0003_does_not_depend_on_live_orm_metadata`
fails if it ever does) - and `0004_catalog_tenancy.py` adds tenant ownership. Rules for the next
revision: write explicit `op.create_table` / `batch_alter_table` calls (never `create_all`),
make them check-first when databases may already contain the change, give constraints explicit
names, add a backfill for existing rows and a data test (see the `0004` tests in
`test_migrations.py` and `test_integration_postgres.py`); the drift test fails the build until the
models and the chain agree.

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
docker compose --profile stack up --build -d postgres redis migrate stack-api worker beat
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
