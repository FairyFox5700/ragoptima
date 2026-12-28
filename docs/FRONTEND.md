# RAGOptima frontend (phase 8)

Next.js 16 (App Router) · TypeScript (strict) · Tailwind 4 · shadcn-style primitives (Radix) · TanStack Query ·
Zod 4 · Recharts · React Flow (`@xyflow/react`). Lives in [`frontend/`](../frontend). Every number on screen is
fetched from the backend; nothing result-like is hardcoded.

> **Integration status (read first).** All 11 screens are built and tested, but they were written
> against the *milestone-1* backend contract (health, capabilities, parameters/validate, demo
> statistics, evaluations, optimization, reports, export). The backend has since gained the
> connector/catalog ([CONNECTORS.md](CONNECTORS.md), [DATASETS.md](DATASETS.md)), analytics
> ([ANALYTICS.md](ANALYTICS.md)) and job/platform ([API.md](API.md), [SECURITY.md](SECURITY.md))
> endpoints. **No screen calls those yet**; the corresponding controls stay rendered as
> "Not yet supported" with a reason that names the backend endpoint. Wiring them is the main
> remaining frontend task (see *Gaps* at the end). Overview in [ARCHITECTURE.md](../ARCHITECTURE.md) section 11.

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

npx playwright test                      # isolated e2e: backend mocked at the network layer, desktop 1280 + mobile 320
RAGOPTIMA_BIN=/path/to/ragoptima npx playwright test -c playwright.live.config.ts   # LIVE e2e against a real backend
```

`PW_CHROMIUM_PATH=/path/to/chrome-headless-shell` makes Playwright reuse an already-installed Chromium
(otherwise `npx playwright install chromium`).

### Pointing the UI at the backend

`NEXT_PUBLIC_API_URL` is inlined at **build** time.

| Mode | `NEXT_PUBLIC_API_URL` | Notes |
|---|---|---|
| Direct | `https://api.example.com` | The browser calls the API cross-origin, so the **backend must send CORS headers** for the UI origin. CORS is **off by default**: set `RAGOPTIMA_CORS_ALLOWED_ORIGINS=https://studio.example.com` (comma-separated explicit origins, no wildcards; `RAGOPTIMA_CORS_ALLOW_CREDENTIALS` is opt-in) on the API, or put a gateway in front. The CSP `connect-src` automatically allows this origin. |
| Same-origin proxy (**default in `.env.example`**) | `/backend` + server env `API_PROXY_TARGET=http://127.0.0.1:8000` | Next rewrites `/backend/*` to the backend. No CORS needed; CSP stays `connect-src 'self'`. Used by the live e2e. |

Optional backend `--api-key` or a platform API key (`auth_mode=api_key`): enter it under **API key** in the top bar. It is sent as `X-API-Key`, stored in
`sessionStorage` only, and never part of the build.

## Screens → real endpoints

| Screen | Route | Endpoints used |
|---|---|---|
| Overview | `/` | `GET /health`, `GET /api/datasets/demo/statistics`, `GET /api/evaluations`, `POST /api/evaluations/baseline`, `GET /api/optimization/{id}` |
| Applications | `/applications` | `GET /health`, `GET /api/application/capabilities`, `GET /api/configurations/parameters` |
| Configuration Studio | `/configuration` | `GET /api/configurations/parameters`, `POST /api/configurations/validate` |
| Dataset Studio | `/datasets` | `GET /api/datasets/demo/statistics` |
| Experiment Builder | `/experiments/new` | `POST /api/optimization/start` (+ parameters, capabilities, evaluations for the form) |
| Live Optimization | `/live` | `POST /api/optimization/start`, then polling `GET /api/evaluations`, `GET /api/optimization/{id}`, `/trials` |
| Experiment Explorer | `/explorer?study=` | `GET /api/optimization/{id}`, `/trials` (server-side sort/filter/paging), `/best-trials`, `/pareto-frontier` |
| Comparison Studio | `/compare?study=` | `GET /api/optimization/{id}/comparison` |
| Parameter Insights | `/insights?study=` | `GET /api/configurations/parameters`, `/api/optimization/{id}/trials` (descriptive stats computed client-side) |
| Recommendations | `/recommendations?study=` | `GET /api/reports/{id}`, `POST /api/optimization/{id}/export` |
| Reports | `/reports?study=` | `GET /api/reports/{id}` |

Visible controls the screen cannot serve are rendered as focusable, `aria-disabled` buttons with a **Not yet supported**
badge and a visible reason; they never fire a request: register application, dataset import/browse, save configuration
version, background scheduling, pause/resume/cancel, model-based parameter importance, ranked next-experiment
suggestions, apply-to-production (never, by design), server-rendered PDF. Apart from apply-to-production and PDF the
backend now has an endpoint for each (see *Gaps*); the screens are just not wired to them yet. All of this applies
equally with platform auth on: enter a key in the top bar (`X-API-Key`).

### Demo mode

Top-bar switch (persisted in `localStorage`). It pins the **inputs** of a study (TPE, quality-first, seed 0, 12 trials,
built-in search space) so a run is reproducible; the results are still produced by the backend. The live e2e runs the demo
twice and asserts identical winner config, scores, trial scores and holdout improvement.

### Live progress without a progress endpoint

`POST /api/optimization/start` blocks until the study ends and only then returns the id. The UI starts the request, then
discovers the new study by polling `GET /api/evaluations?kind=baseline` for a study id it has not seen (the backend
serialises optimizations, so this is unambiguous), and polls `/api/optimization/{id}` + `/trials` for real trial counts.

## Design / engineering notes

* Surface: **Monitor/Operate** (dense tables and charts, no hero). Light, contrast-checked theme; teal accent; system fonts.
* Accessibility: skip link, visible 3px focus ring, every control >= 44x44 CSS px (asserted in e2e at 1280 and 320),
  labelled fields with `aria-describedby`/`aria-invalid`, focusable scroll regions, charts with text summaries and a
  "View data as table" alternative, `prefers-reduced-motion` respected, axe (WCAG 2.2 AA) serious/critical checked on all screens.
* CSP: per-request nonce in `src/proxy.ts` (`script-src 'nonce-…' 'strict-dynamic'`, `style-src 'nonce-…'`, no
  `unsafe-inline`/`unsafe-eval` in production). Handled in code: Zod runs `jitless` (its JIT probe uses `new Function`),
  progress bars are SVG (no inline `style`), `react-remove-scroll` gets `__webpack_nonce__` (`CspNonce`), charts and the
  diagram render client-side only.
* Hydration: screens render only after mount (`ClientOnly`) because they depend on browser-only query state.
* Contracts: `src/lib/api/schemas.ts` (Zod) validates every response; drift surfaces as a "contract" error instead of bad UI.
  `e2e/fixtures/*.json` are payloads **recorded from a real backend 0.1.0** and are the mocked contract for isolated tests.
* Light theme only (no dark mode yet).

## Gaps (backend and frontend)

Re-assessed against the merged backend. **Still true:**

1. **CORS exists but is opt-in** (`RAGOPTIMA_CORS_ALLOWED_ORIGINS`, see above); the `/backend` rewrite avoids it and stays the `.env.example` default. The UI itself is unchanged.
2. **`GET /api/optimization` (tenant-scoped list of studies) now exists in the backend**, but the UI does not call it yet: it still remembers study ids in `localStorage` and verifies them with `GET /api/optimization/{id}`. Wiring the Overview/Explorer to the list endpoint is a frontend task.
3. **`POST /api/optimization/start` is synchronous with no progress stream**; the Live screen uses it, with the polling workaround above. Studies can only run in the background via `POST /api/jobs/optimization` (not used by the UI).
4. **Metric naming mismatch:** `/comparison` is keyed by per-case names (`latency_ms`, `cost`, `*_tokens`) while regressions/aggregates use `p95_latency_ms`, `cost_per_query`. The UI maps them (`REGRESSION_ALIASES`). Paired-comparison means can differ slightly from aggregate holdout means (only paired, non-null cases).
5. `GET /api/evaluations` is oldest-first with `limit <= 200`, so study discovery reads the newest page via `offset`.
6. Reports are JSON only (no PDF); the UI offers browser print and a JSON download of the fetched report.
7. **Optimization studies cannot target registered applications / imported datasets / saved search spaces** (backend), so even a wired Applications or Dataset screen could not run a study on them yet.

**Backend endpoints that now exist but no screen uses (frontend wiring gaps):**

| Missing in the UI | Backend endpoint(s) | Screen |
|---|---|---|
| register / test / preview applications | `/api/applications`, `…/test-connection`, `…/preview-request`, `/api/connectors/types` | Applications |
| dataset import, versions, cases, quality | `/api/datasets/*` | Dataset Studio |
| save configuration versions, diff, history | `/api/configurations`, `…/versions`, `…/diff` | Configuration Studio |
| search-space CRUD | `/api/search-spaces` | Experiment Builder |
| background jobs, pause / resume / cancel | `/api/jobs/*` | Experiment Builder, Live |
| parameter importance, sensitivity, recommendations | `/api/optimization/{id}/parameter-importance`, `…/recommendations`, … | Parameter Insights, Recommendations |
| comparisons, regression config | `/api/comparisons` | Comparison Studio |
| metric / evaluator catalog (static label table is used instead) | `/api/metrics`, `/api/evaluators` | all |

**Contract note (fixed during integration QA):** `GET /api/configurations/parameters` became a paginated
envelope (`{total, limit, offset, items}`) in the merged backend. `ParameterList` in `schemas.ts` accepts both the
old bare array (recorded fixtures) and the envelope, and the client requests `?limit=200`. The other fifteen
endpoints the UI uses were re-checked against payloads dumped from the merged backend and parse unchanged.
The recorded fixtures in `e2e/fixtures` are from backend 0.1.0 before the merge; the live e2e
(`playwright.live.config.ts`) was **not** re-run against the merged backend.
