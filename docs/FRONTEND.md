# RAGOptima frontend (phase 8)

Next.js 16 (App Router) · TypeScript (strict) · Tailwind 4 · shadcn-style primitives (Radix) · TanStack Query ·
Zod 4 · Recharts · React Flow (`@xyflow/react`). Lives in [`frontend/`](../frontend). Every number on screen is
fetched from the backend; nothing result-like is hardcoded.

> **Integration status.** All 11 screens are wired to the merged backend: the milestone-1 endpoints (health,
> capabilities, parameters/validate, evaluations, optimization, reports, export) **and** the connector/catalog
> ([CONNECTORS.md](CONNECTORS.md), [DATASETS.md](DATASETS.md)), analytics ([ANALYTICS.md](ANALYTICS.md)) and
> job/platform ([API.md](API.md), [SECURITY.md](SECURITY.md)) endpoints. The synchronous demo flow
> (`POST /api/optimization/start`) is unchanged. Controls whose endpoint genuinely does not exist stay rendered as
> "Not yet supported" with a reason (see *Remaining unsupported controls*). `GET /api/studies` is a client contract
> only until the backend sibling branch lands; the UI feature-detects it. Overview in
> [ARCHITECTURE.md](../ARCHITECTURE.md) section 11.

## Setup and commands (exact)

Requires Node >= 20.9 (developed on 26.12.1) and a running backend (`ragoptima serve --port 8000`).

```bash
cd frontend
npm ci                                   # exact, lock-file install
cp .env.example .env.local               # edit NEXT_PUBLIC_API_URL if needed

npm run dev                              # http://localhost:3000
npm run lint                             # eslint (next core-web-vitals + typescript)
npm run typecheck                        # tsc --noEmit
npm test                                 # vitest (unit + component; mocked ApiClient using recorded payloads)
npm run build                            # next build (production)
npm start                                # next start -p 3000
npm run audit                            # npm audit --audit-level=moderate
npm run verify                           # lint + typecheck + test + build

npm run e2e                              # isolated e2e: backend mocked at the network layer, desktop 1280 + mobile 320
RAGOPTIMA_BIN=/path/to/ragoptima npx playwright test -c playwright.live.config.ts   # LIVE e2e against a real backend
```

`PW_CHROMIUM_PATH=/path/to/chrome-headless-shell` makes Playwright reuse an already-installed Chromium
(otherwise `npx playwright install chromium`).

### Pointing the UI at the backend

`NEXT_PUBLIC_API_URL` is inlined at **build** time.

| Mode | `NEXT_PUBLIC_API_URL` | Notes |
|---|---|---|
| Direct | `https://api.example.com` | The browser calls the API cross-origin, so the **backend must send CORS headers** for the UI origin, allow the `X-API-Key`, `X-Tenant-ID`, `X-Request-ID` and `Idempotency-Key` request headers, and expose `Retry-After` and `X-Request-ID` (otherwise 429 hints and request ids are not readable). `ragoptima serve` has no CORS middleware (see gaps), so use this only behind a gateway that adds them. The CSP `connect-src` automatically allows this origin. |
| Same-origin proxy (**default in `.env.example`**) | `/backend` + server env `API_PROXY_TARGET=http://127.0.0.1:8000` | Next rewrites `/backend/*` to the backend. No CORS needed; response headers pass through; CSP stays `connect-src 'self'`. Used by the live e2e. |

### API key, tenant and roles

Top bar → **API key** opens a dialog with the key (`X-API-Key`) and an optional tenant label (`X-Tenant-ID`).

* Both live in **`sessionStorage` only** (gone when the tab closes), never in `localStorage`, never in the build. Saving or
  clearing resets every cached query so one key's data is never shown under another. A chip in the top bar shows the
  tenant label and a non-reversible short key id (never the key).
* The **tenant is derived from the key by the backend**. The label is informational (gateways, logs) and scopes the
  browser's remembered-studies list per tenant; the UI never relies on it for authorisation. A foreign tenant's
  resource answers `404 not found`, which the UI shows as "does not exist for your tenant".
* Every request carries a fresh `X-Request-ID` (also shown on 401/403 errors for support).
* **401** → "API key required" with an *Enter API key* button that opens the dialog. **403 `forbidden`** → "Permission
  denied", naming the role needed (`read`→viewer, `run`→operator, `approve`→approver, `manage`→admin). **429** →
  "Rate limited" with the `Retry-After` seconds. **409 `invalid_transition`** (job controls) and row-level
  `422` import problems are shown verbatim. Roles: viewer < operator < approver < admin.

## Screens → real endpoints

| Screen | Route | Endpoints used |
|---|---|---|
| Overview | `/` | `GET /health`, `GET /api/datasets/demo/statistics`, `GET /api/evaluations`, `POST /api/evaluations/baseline`, `GET /api/optimization/{id}`, **`GET /api/studies?limit&offset`** (paged list; falls back to remembered ids if the route is missing) |
| Applications | `/applications` | `GET /health`, `GET /api/application/capabilities`, `GET /api/connectors/types`, `POST /api/connectors/validate`, `GET/POST /api/applications`, `DELETE /api/applications/{id}`, `POST …/test-connection`, `GET …/capabilities[?live]`, `POST …/preview-request` |
| Configuration Studio | `/configuration` | `GET /api/configurations/parameters` (+`?source=custom`), `POST/DELETE …/parameters`, `GET …/constraints`, `POST …/validate`, `GET/POST /api/configurations`, `POST …/{id}/versions`, `GET …/{id}/history`, `GET …/{a}/diff/{b}` |
| Dataset Studio | `/datasets` | `GET/POST /api/datasets`, `POST /api/datasets/import`, `DELETE …/{id}`, `GET …/{id}`, `/statistics`, `/quality`, `/versions`, `/cases` |
| Experiment Builder | `/experiments/new` | `POST /api/optimization/start` (synchronous), **`POST /api/jobs/optimization`** (background, with `Idempotency-Key`), `GET/POST/DELETE /api/search-spaces`, `POST …/validate` (+ parameters, capabilities, evaluations for the form) |
| Live Optimization | `/live` | `POST /api/optimization/start`, then polling `GET /api/evaluations`, `GET /api/optimization/{id}`, `/trials`; background jobs: `GET /api/jobs`, `GET /api/jobs/{id}`, `POST …/pause`, `…/resume`, `…/cancel` (`/live?job=<id>`) |
| Experiment Explorer | `/explorer?study=` | `GET /api/optimization/{id}`, `/trials` (server-side sort/filter/paging), `/best-trials`, `/pareto-frontier` |
| Comparison Studio | `/compare?study=` | `GET /api/optimization/{id}/comparison`, `GET /api/evaluations?study_id=`, `POST /api/comparisons`, `GET /api/comparisons[?study_id]`, `GET /api/comparisons/{id}` |
| Parameter Insights | `/insights?study=` | `GET /api/configurations/parameters`, `/api/optimization/{id}/trials` (descriptive stats computed client-side), `GET /api/optimization/{id}/parameter-importance`, `/sensitivity` |
| Recommendations | `/recommendations?study=` | `GET /api/reports/{id}`, `POST /api/optimization/{id}/export`, `GET /api/optimization/{id}/recommendations` |
| Reports | `/reports?study=` | `GET /api/reports/{id}`, `POST /api/reports/{id}/analytics` |

Details worth knowing:

* **Applications**: register by connector type + JSON definition (validated by the backend first; secrets are `env:NAME`
  references, never typed here), test connection (step table, optional sample question), capabilities (static or `live`),
  request preview, delete with confirmation. The built-in simulated application is always listed and cannot be deleted.
* **Configuration Studio**: validation can be scoped to an application (flags parameters it does not support). Saving
  stores an immutable content-hashed version; edits relative to a selected version are saved as a *derived* version
  (`/versions`), with history and a two-version diff (`requires_reindex` is shown). Custom parameters are validated
  client-side with the same rules as the backend, then created/deleted; they are shared by all tenants of a deployment.
* **Datasets**: import CSV/JSON/JSONL (file or paste; ≤ 10 MiB, ≤ 20 000 rows) or create from a JSON array of cases;
  `on_error` skip/fail; row-level problems are listed. Holdout questions are **never fetched**: the case browser reads
  train/validation only (the backend answers `holdout_protected` otherwise).
* **Experiment Builder**: *Start optimization* is the existing synchronous path. *Run in background* submits a job
  (`max_trials` up to 5000, `max_seconds` up to 604 800) and opens `/live?job=…`. The `Idempotency-Key` is generated per
  request body and **reused when the identical request is retried** after a failure, so a lost response cannot create a
  duplicate job. Search spaces can be validated (dimension count, grid size, re-index parameters, warnings), saved,
  loaded into the form and deleted. Enter in the "save as" field never starts a study.
* **Live**: the job panel shows state, attempt, trials/best of the current attempt (progress is per attempt), and
  Pause/Resume/Cancel enabled only for legal transitions (the backend remains the authority and its 409 is shown).
  Pause and cancel are cooperative (honoured after the current trial); grid search cannot be paused. The jobs list has a
  status filter and paging; jobs of other tenants do not appear.
* **Analytics** are computed from **train-partition trials only** and shown with their caveats, sampling note,
  confidence labels (`insufficient` is shown as "not enough trials", never as a ranking) and *Recompute*. Recommendations
  are rendered as hypotheses ("association only", with supporting-trial ids), not conclusions. Paired comparisons need two
  stored evaluations of the same partition; comparing existing holdout evaluations reads them but never runs a new
  holdout evaluation (the single-holdout rule stays on the backend). The analytics report is generated with POST (idempotent;
  there is deliberately no GET probe, which would log a 404 per visit).

### Remaining unsupported controls

Rendered as focusable, `aria-disabled` buttons with a **Not yet supported** badge and a visible reason; they never fire a
request: **recurring schedule** (no scheduler endpoint; jobs run once), **server-rendered PDF** (reports are JSON only),
**apply to production** (never, by design: the UI only exports a configuration after explicit approval).

### Graceful feature detection

An endpoint that does not exist is recognised as FastAPI's bare `404 {"error":{"code":"not_found","message":"Not Found"}}`
(`isMissingEndpoint`); a missing *resource* has a specific message and is **not** treated as a missing route. On such a backend
the control degrades to the "Not yet supported" pattern (applications, saved configurations, saved search spaces, importance,
recommendations, comparisons, analytics report), the datasets screen shows the single legacy demo dataset, the jobs list says
the platform layer is absent, and the studies list falls back to browser-remembered ids. Browsers log the 404 probe
as a console message; that is the only tolerated noise and exists only on a backend without the route.

### Studies list contract (`GET /api/studies`)

Client contract, awaiting the backend sibling branch: query `limit` (≤ 200) and `offset`; response
`{total, limit, offset, items: [{id, name, algorithm, status, created_at, n_trials?, stop_reason?, simulated?}]}`, scoped
to the caller's tenant. Validated by `StudyPage` in `schemas-platform.ts` and `e2e/fixtures/studies-list.json` (built from
the documented contract, not recorded). The Overview shows it paged (6 per page) and the study picker offers the newest 50.
Until the route exists the screens use the remembered-ids list, so nothing breaks.

### Demo mode

Top-bar switch (persisted in `localStorage`). It pins the **inputs** of a study (TPE, quality-first, seed 0, 12 trials,
built-in search space) so a run is reproducible; the results are still produced by the backend. The live e2e runs the demo
twice and asserts identical winner config, scores, trial scores and holdout improvement. Demo mode applies to both
*Start optimization* and *Run in background*.

### Live progress of a synchronous study

`POST /api/optimization/start` blocks until the study ends and only then returns the id. The UI starts the request, then
discovers the new study by polling `GET /api/evaluations?kind=baseline` for a study id it has not seen (the backend
serialises optimizations, so this is unambiguous), and polls `/api/optimization/{id}` + `/trials` for real trial counts.
A background job instead exposes its `study_id` on `GET /api/jobs/{id}`.

## Design / engineering notes

* Surface: **Monitor/Operate** (dense tables and charts, no hero). Light, contrast-checked theme; teal accent; system fonts.
* Accessibility: skip link, visible 3px focus ring, every control >= 44x44 CSS px (asserted in e2e at 1280 and 320),
  labelled fields with `aria-describedby`/`aria-invalid`, focusable scroll regions, charts with text summaries and a
  "View data as table" alternative, `prefers-reduced-motion` respected, axe (WCAG 2.2 AA) serious/critical checked on all
  screens **and on every newly wired flow** (visible text of a control must be contained in its accessible name).
* CSP: per-request nonce in `src/proxy.ts` (`script-src 'nonce-…' 'strict-dynamic'`, `style-src 'nonce-…'`, no
  `unsafe-inline`/`unsafe-eval` in production). Handled in code: Zod runs `jitless` (its JIT probe uses `new Function`),
  progress bars are SVG (no inline `style`), `react-remove-scroll` gets `__webpack_nonce__` (`CspNonce`), charts and the
  diagram render client-side only.
* Hydration: screens render only after mount (`ClientOnly`) because they depend on browser-only query state.
* Contracts: `src/lib/api/schemas*.ts` (Zod; milestone-1, catalog, platform, analytics) validate every response; drift surfaces
  as a "contract" error instead of bad UI. Hooks: `hooks.ts` (core), `hooks-catalog.ts`, `hooks-platform.ts` (jobs, studies,
  analytics). Mutations invalidate the queries they affect.
* Retries: queries retry network/timeout errors twice with backoff, never HTTP or contract errors; mutations never retry.
* Tests: unit/component (`npm test`) cover every wired control with a mocked `ApiClient` and the recorded payloads
  (`wiring.test.tsx`), the contract of every recorded payload (`contract-platform.test.ts`), headers (tenant, request id,
  idempotency key, API key), 401/403/429/409/422 handling and the missing-endpoint detection. Playwright
  (`e2e/wired.spec.ts` + `e2e/smoke.spec.ts`, desktop 1280 and mobile 320) drives each flow against a **stateful mock**
  (`e2e/support/catalog-routes.ts`: applications, configurations, search spaces, datasets, jobs with legal transitions,
  analytics) and asserts requests/bodies, no console/CSP errors, no horizontal overflow, 44 px targets and axe. The mock has
  modes for an older backend (`legacy`), `forbid` (403), `rateLimit` (429) and `noStudiesList`.
* `e2e/fixtures/*.json`: see `e2e/fixtures/README.md` for which payloads were recorded from the real backend and which
  (only `studies-list.json`) come from the documented contract.
* Light theme only (no dark mode yet).

## Gaps (backend and frontend)

**Still true:**

1. **No CORS middleware** in `ragoptima.api.app`: a direct cross-origin `NEXT_PUBLIC_API_URL` needs a gateway that adds CORS (and exposes `Retry-After`/`X-Request-ID`); the `/backend` rewrite avoids it (the `.env.example` default).
2. **`GET /api/studies` does not exist yet in the merged backend** (`Repository.list_studies` exists but is not exposed; a sibling branch implements it). The UI already speaks the contract above and falls back to remembered ids when the route is missing.
3. **`POST /api/optimization/start` is synchronous with no progress stream**; the Live screen uses it with the polling workaround above. Background jobs (`/api/jobs/optimization`) are now wired, but a job's progress is only `trials_this_attempt` / `best_score_this_attempt`; the trial table for a job's study is read from the study endpoints as for any study.
4. **Metric naming mismatch:** `/comparison` is keyed by per-case names (`latency_ms`, `cost`, `*_tokens`) while regressions/aggregates use `p95_latency_ms`, `cost_per_query`. The UI maps them (`REGRESSION_ALIASES`). Paired-comparison means can differ slightly from aggregate holdout means (only paired, non-null cases).
5. `GET /api/evaluations` is oldest-first with `limit <= 200`, so study discovery reads the newest page via `offset`; the paired-comparison picker lists at most 200 evaluations of the study.
6. Reports are JSON only (no PDF); the UI offers browser print and a JSON download of the fetched report and of the analytics report.
7. **Optimization studies cannot target registered applications / imported datasets / saved search spaces** (backend): an application can be registered, tested and previewed, a dataset imported and a search space saved, but *Start optimization* and *Run in background* still run on the built-in simulated application, demo dataset and the form's (or built-in) search space; a saved search space is loaded **into the form**, which is then submitted inline. The UI says so where it matters; wiring study → application/dataset is backend work.
8. Recurring schedules have no endpoint (see above).
9. Metric / evaluator catalog (`/api/metrics`, `/api/evaluators`) is not used; a static label table is.
10. The **live e2e** (`playwright.live.config.ts`) was not re-run against the merged backend or the sibling studies-list branch; the mocked e2e uses recorded payloads from the merged backend (see fixtures README).
11. Custom parameters are global to a deployment (backend), not per tenant; deleting one referenced by a saved configuration is a backend decision (its error is shown).

**Contract notes:** `GET /api/configurations/parameters` is a paginated envelope (`{total, limit, offset, items}`) in the
merged backend. `ParameterList` accepts both the old bare array and the envelope (and keeps `source`), the client requests
`?limit=200`, and filters `source` client-side too in case an older backend ignores the filter. Catalog list endpoints share
the envelope `{total, limit, offset, sort, order, items}`; errors are `{error:{code, message, details?:{errors:[{row, field,
message}]}}}`. Recorded payloads of the catalog/platform/analytics set come from the merged backend (see fixtures README).
