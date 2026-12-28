import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { dirname } from "node:path";
import { expectNoOverflow, expectNoSeriousA11yViolations, expectTouchTargets, watchPage } from "../support/checks";

/**
 * LIVE tests: real `ragoptima serve` behind the production Next build (same-origin /backend proxy).
 * Nothing is mocked; every assertion compares the UI with what the API itself returns.
 */
const API = `http://127.0.0.1:${process.env.LIVE_API_PORT ?? 8780}`;
const STATE_FILE = `${process.env.LIVE_DATA_DIR ?? "./.live-data"}/e2e-state.json`;

const get = async <T = any>(request: APIRequestContext, path: string): Promise<T> => {
  const res = await request.get(`${API}${path}`);
  expect(res.ok(), `${path} -> ${res.status()}`).toBe(true);
  return (await res.json()) as T;
};

const readState = (): { studyIds: string[] } => (existsSync(STATE_FILE) ? JSON.parse(readFileSync(STATE_FILE, "utf8")) : { studyIds: [] });
const writeState = (s: { studyIds: string[] }) => {
  mkdirSync(dirname(STATE_FILE), { recursive: true });
  writeFileSync(STATE_FILE, JSON.stringify(s));
};

/** Turn demo mode on, run the deterministic demo from Overview, wait for it and return the study id. */
async function runDemoStudy(page: Page): Promise<{ studyId: string; sawLiveProgress: boolean; sawDiscovery: boolean }> {
  await page.goto("/");
  const sw = page.getByRole("switch", { name: "Demo mode" });
  if ((await sw.getAttribute("aria-checked")) !== "true") await sw.click();
  await page.getByRole("button", { name: "Run deterministic demo study" }).click();
  await expect(page).toHaveURL(/\/live$/);
  await expect(page.getByTestId("run-status")).toHaveText("running");
  // live progress: the study is discovered while the synchronous POST is pending and its real trial count is shown.
  // A warm backend finishes 12 trials in a few seconds, so intermediate counts are only guaranteed to be sampled sometimes.
  let sawLiveProgress = false;
  let sawDiscovery = false;
  const finished = page.getByText("Study finished");
  for (let i = 0; i < 800 && !(await finished.isVisible()); i++) {
    const bar = page.getByRole("progressbar", { name: "Trials used" });
    if (await bar.isVisible()) {
      sawDiscovery = true;
      const n = Number(await bar.getAttribute("aria-valuenow"));
      if (n > 0 && n < 12) sawLiveProgress = true;
    }
    await page.waitForTimeout(200);
  }
  await expect(finished).toBeVisible({ timeout: 30_000 });
  const href = await page.getByRole("link", { name: "Compare on holdout" }).getAttribute("href");
  const studyId = new URL(href!, "http://x").searchParams.get("study")!;
  return { studyId, sawLiveProgress, sawDiscovery };
}

test.describe.configure({ mode: "serial" });

test("live backend: health, dataset, capabilities and parameters shown in the UI equal the API's", async ({ page, request }) => {
  const watch = await watchPage(page);
  const [health, dataset, caps, params] = await Promise.all([
    get(request, "/health"),
    get(request, "/api/datasets/demo/statistics"),
    get(request, "/api/application/capabilities"),
    get(request, "/api/configurations/parameters"),
  ]);

  await page.goto("/");
  await expect(page.getByTestId("backend-status")).toContainText(`v${health.version}`);
  await expect(page.getByTestId("simulated-banner")).toBeVisible();
  await expect(page.getByText(String(dataset.n_cases), { exact: true }).first()).toBeVisible();
  await expectNoOverflow(page);

  await page.goto("/datasets");
  await expect(page.getByRole("heading", { name: "Quality checks" })).toBeVisible();
  // the chart's data table sits in a collapsed <details>, so address it by attribute rather than by (hidden) role
  const partitions = page.locator('[role="region"][aria-label="Partitions data"]');
  for (const [name, n] of Object.entries<number>(dataset.partitions)) {
    await expect(partitions).toContainText(name.charAt(0).toUpperCase() + name.slice(1));
    await expect(partitions).toContainText(String(n));
  }
  await expect(page.getByText(dataset.content_hash.slice(0, 12))).toBeVisible();

  await page.goto("/applications");
  await expect(page.getByRole("heading", { name: "Tunable parameters" })).toBeVisible();
  await expect(page.getByText(`${caps.supported_parameters.length} supported`)).toBeVisible();

  await page.goto("/configuration");
  const paramList: { display_name: string }[] = Array.isArray(params) ? params : params.items; // envelope since the catalog API
  for (const p of paramList.slice(0, 5)) await expect(page.getByLabel(p.display_name, { exact: true })).toBeVisible();
  await page.getByLabel("Chunk size").fill("100");
  await page.getByRole("button", { name: "Validate with backend" }).click();
  await expect(page.getByText("Invalid configuration")).toBeVisible();
  await expect(page.getByText(/chunk_size: 100 outside \[200\.0, 2000\.0\]/)).toBeVisible();
  await page.getByRole("button", { name: "Reset to defaults" }).click();
  await page.getByRole("button", { name: "Validate with backend" }).click();
  await expect(page.getByText("Valid configuration")).toBeVisible();
  expect(watch.problems.filter((p) => !/Failed to load resource/.test(p)), watch.problems.join("\n")).toEqual([]);
});

test("live backend: baseline evaluation button runs POST /api/evaluations/baseline and the table matches the API", async ({ page, request }) => {
  await page.goto("/");
  const done = page.waitForResponse((r) => r.url().endsWith("/backend/api/evaluations/baseline") && r.request().method() === "POST");
  await page.getByRole("button", { name: "Run baseline evaluation" }).click();
  const res = await done;
  expect(res.status()).toBe(200);
  const ev = await res.json();
  const table = page.getByRole("region", { name: "Baseline metrics" });
  await expect(table.getByText(Number(ev.metrics.answer_correctness).toFixed(3), { exact: true })).toBeVisible();
  const list = await get(request, "/api/evaluations?kind=baseline&limit=200");
  expect(list.items.some((e: { id: string }) => e.id === ev.id)).toBe(true);
});

test("live backend: deterministic demo study runs end-to-end with real live progress, and is reproducible", async ({ page, request }) => {
  const watch = await watchPage(page);
  const first = await runDemoStudy(page);
  expect(first.sawDiscovery, "the in-flight study must be discovered while the synchronous POST is pending").toBe(true);
  if (test.info().project.name === "desktop") {
    expect(first.sawLiveProgress, "desktop: Live screen should show 0 < trials < 12 while the POST is pending").toBe(true);
  }

  const s1 = await get(request, `/api/optimization/${first.studyId}`);
  expect(s1.status).toBe("completed");
  expect(s1.n_trials).toBe(12);
  expect(s1.spec.seed).toBe(0);
  await expect(page.getByTestId("run-status")).toHaveText("completed");

  // second identical demo run → identical numbers (backend determinism), different study id
  const second = await runDemoStudy(page);
  expect(second.studyId).not.toBe(first.studyId);
  const s2 = await get(request, `/api/optimization/${second.studyId}`);
  expect(s2.summary.winner_config).toEqual(s1.summary.winner_config);
  expect(s2.summary.winner_train_score).toBe(s1.summary.winner_train_score);
  expect(s2.summary.winner_validation_score).toBe(s1.summary.winner_validation_score);
  expect(s2.summary.holdout_improvement).toBe(s1.summary.holdout_improvement);
  expect(s2.summary.baseline_score).toBe(s1.summary.baseline_score);
  const t1 = await get(request, `/api/optimization/${first.studyId}/trials?limit=50`);
  const t2 = await get(request, `/api/optimization/${second.studyId}/trials?limit=50`);
  expect(t2.items.map((t: { score: number }) => t.score)).toEqual(t1.items.map((t: { score: number }) => t.score));

  writeState({ studyIds: [first.studyId, second.studyId] });
  expect(watch.problems.filter((p) => !/Failed to load resource/.test(p)), watch.problems.join("\n")).toEqual([]);
});

test("live backend: study screens show exactly what the API returns", async ({ page, request }) => {
  const [id] = readState().studyIds;
  test.skip(!id, "needs the study created by the previous test");
  const watch = await watchPage(page);
  const study = await get(request, `/api/optimization/${id}`);
  const trials = await get(request, `/api/optimization/${id}/trials?limit=500`);
  const report = await get(request, `/api/reports/${id}`);
  const comparison = await get(request, `/api/optimization/${id}/comparison`);

  // Explorer: row count and best-first ordering come from the API
  await page.goto(`/explorer?study=${id}`);
  const table = page.getByRole("region", { name: "Trials" });
  await expect(table.getByRole("row")).toHaveCount(trials.items.length + 1);
  await page.getByLabel("Sort by").selectOption("score");
  await page.getByLabel("Order").selectOption("desc");
  const best = Math.max(...trials.items.map((t: { score: number }) => t.score));
  await expect(table.getByRole("row").nth(1).getByRole("cell").nth(2)).toHaveText(best.toFixed(4));
  await expectNoOverflow(page);

  // Compare: n_cases and every metric's delta
  await page.goto(`/compare?study=${id}`);
  await expect(page.getByText(`Holdout comparison · ${comparison.n_cases} unseen cases`)).toBeVisible();
  const rows = page.getByRole("region", { name: "Holdout metric comparison" }).getByRole("row");
  await expect(rows).toHaveCount(Object.keys(comparison.metrics).length + 1);
  await expectNoOverflow(page);

  // Recommendations: the verdict text is the backend's, verbatim
  await page.goto(`/recommendations?study=${id}`);
  await expect(page.getByTestId("verdict-text")).toHaveText(report.verdict.text);

  // Export through the real gated endpoint
  await page.getByLabel("Approved by").fill("live-e2e");
  await page.getByRole("button", { name: "Approve & export" }).click();
  await expect(page.getByText(/was not applied to any production system/)).toBeVisible();
  await expect(page.getByLabel("Exported configuration")).toContainText(`config_id: ${study.summary.winner_config_id}`);

  // Report + insights + live screen for the finished study
  await page.goto(`/reports?study=${id}`);
  await expect(page.getByTestId("report")).toBeVisible();
  await expect(page.getByText(report.limitations[0].slice(0, 40))).toBeVisible();
  await page.goto(`/insights?study=${id}`);
  await expect(page.getByText("Descriptive, not causal")).toBeVisible();
  await expect(page.getByRole("img", { name: /Strongest association/ })).toBeVisible();

  await page.waitForLoadState("networkidle");
  expect(watch.problems.filter((p) => !/Failed to load resource/.test(p)), watch.problems.join("\n")).toEqual([]);
});

test("live backend: a11y, touch targets and 320px/desktop overflow on the study screens", async ({ page }) => {
  const [id] = readState().studyIds;
  test.skip(!id, "needs the study created by the earlier test");
  const watch = await watchPage(page);
  for (const path of ["/", "/applications", "/configuration", "/datasets", "/experiments/new", "/live", `/explorer?study=${id}`, `/compare?study=${id}`, `/insights?study=${id}`, `/recommendations?study=${id}`, `/reports?study=${id}`]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.waitForLoadState("networkidle");
    await expectNoOverflow(page);
    await expectTouchTargets(page);
  }
  expect(watch.problems.filter((p) => !/Failed to load resource/.test(p)), watch.problems.join("\n")).toEqual([]);
  await page.goto(`/reports?study=${id}`);
  await expect(page.getByTestId("report")).toBeVisible();
  await expectNoSeriousA11yViolations(page);
});
