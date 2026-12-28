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
* **Registered-target set** (`target-*.json`): recorded in-process from the current backend through its real routes
  (`GET /api/optimization`, applications, datasets + versions, search spaces + versions, a synchronous start and a job
  with targets, and the recorded refusals: space/application mismatch, inline space + id, unknown dataset/version,
  version without id, and the demo search space with a registered application — the last copied from a live run).
  `studies-list.json` uses that recorded item shape keyed to the two original recorded studies.
