# e2e fixtures

JSON payloads used by the unit tests (`src/test/fixtures.ts`) and the mocked Playwright backend
(`e2e/support/mock-backend.ts`, `e2e/support/catalog-routes.ts`).

* **Original set** (`health`, `capabilities`, `parameters`, `study*`, `trials*`, `report*`, `pareto*`, `comparison`,
  `evaluations`, `baseline-run`, `validate-*`, `export`, `start`, `best-trials`, `dataset-stats`): recorded from a real
  `ragoptima serve` (backend 0.1.0, simulated demo, `world_seed=7`).
* **Catalog / platform / analytics set** (`application*`, `applications-list`, `connector-*`, `configuration*`,
  `constraints`, `parameter*`, `search-space*`, `dataset-*` (except `dataset-stats`), `datasets-list`, `job-*`,
  `jobs-list`, `an-*`, `comparison-created`, `comparisons-list`, `evaluations-study`): dumped from the *merged*
  backend app (final-backend-integration, in-process, simulated demo) through its real routes, then re-keyed so every
  study id equals the id of `study.json` (so screens can link them). Nothing was invented or hand-edited beyond that
  re-keying.
* `studies-list.json`: **not** recorded. `GET /api/studies` does not exist in the merged backend (it answered 404);
  the file is built from the documented contract (`{total, limit, offset, items: [{id, name, algorithm, status,
  stop_reason, simulated, created_at, n_trials}]}`) with the two recorded studies, and is what the sibling backend
  branch is expected to return. Replace it with a recording once that branch lands.
