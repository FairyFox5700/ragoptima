import { expect, test } from "@playwright/test";
import { expectNoOverflow, expectNoSeriousA11yViolations, expectTouchTargets, watchPage } from "./support/checks";
import { installMockBackend, load, NSGA_ID, STUDY_ID } from "./support/mock-backend";

const SCREENS: { path: string; h1: string; ready: string | RegExp }[] = [
  { path: "/", h1: "Overview", ready: "Baseline quality" },
  { path: "/applications", h1: "Applications", ready: "Tunable parameters" },
  { path: "/configuration", h1: "Configuration Studio", ready: "Document processing" },
  { path: "/datasets", h1: "Dataset Studio", ready: "Quality checks" },
  { path: "/experiments/new", h1: "Experiment Builder", ready: "4 · Budget" },
  { path: "/live", h1: "Live Optimization", ready: "No study is running" },
  { path: `/explorer?study=${STUDY_ID}`, h1: "Experiment Explorer", ready: "Score by trial" },
  { path: `/compare?study=${STUDY_ID}`, h1: "Comparison Studio", ready: "All metrics" },
  { path: `/insights?study=${STUDY_ID}`, h1: "Parameter Insights", ready: "Rank correlation with score" },
  { path: `/recommendations?study=${STUDY_ID}`, h1: "Recommendations", ready: "Approve and export" },
  { path: `/reports?study=${STUDY_ID}`, h1: "Reports", ready: "Limitations" },
];

test.describe("all 11 screens", () => {
  for (const s of SCREENS) {
    test(`${s.h1}: renders real data, no console/CSP errors, no overflow, 44px targets, a11y`, async ({ page }) => {
      const watch = await watchPage(page);
      const api = await installMockBackend(page);
      await page.goto(s.path);
      await expect(page.getByRole("heading", { level: 1, name: s.h1 })).toBeVisible();
      await expect(page.getByText(s.ready, { exact: false }).first()).toBeVisible();
      // let charts / diagrams settle
      await page.waitForLoadState("networkidle");
      await expect(page.getByTestId("backend-status")).toContainText("Backend ok");
      await expectNoOverflow(page);
      await expectTouchTargets(page);
      expect(watch.problems, watch.problems.join("\n")).toEqual([]); // before axe, which injects its own probes
      await expectNoSeriousA11yViolations(page);
      expect(api.requests.length).toBeGreaterThan(0);
      expect(api.requests.every((r) => r.path.startsWith("/") && !r.path.includes("undefined"))).toBe(true);
    });
  }
});

test("Overview: backend down → actionable error; recovers on Retry", async ({ page }) => {
  const watch = await watchPage(page);
  const api = await installMockBackend(page, { down: true });
  await page.goto("/");
  await expect(page.getByRole("alert").filter({ hasText: "Backend unreachable" }).first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId("backend-status")).toContainText("unreachable");
  api.setDown(false);
  await page.getByRole("button", { name: "Retry" }).first().click();
  await expect(page.getByText("Healthy").first()).toBeVisible();
  await expectNoOverflow(page);
  // the only tolerated noise: the browser's own network-failure logs while the backend was down
  expect(watch.problems.filter((p) => !/Failed to load resource|ERR_|net::/i.test(p))).toEqual([]);
});

test("every 'not yet supported' control is visibly disabled, explained, focusable and makes no request", async ({ page }) => {
  const api = await installMockBackend(page);
  const cases = [
    { path: "/applications", name: /register another application/i },
    { path: "/datasets", name: /import csv/i },
    { path: "/experiments/new", name: /schedule \/ run in background/i },
    { path: "/configuration", name: /save configuration version/i },
    { path: `/insights?study=${STUDY_ID}`, name: /model-based importance/i },
    { path: `/reports?study=${STUDY_ID}`, name: /server-rendered pdf/i },
    { path: `/recommendations?study=${STUDY_ID}`, name: /apply to production/i },
  ];
  for (const c of cases) {
    await page.goto(c.path);
    const btn = page.getByRole("button", { name: c.name });
    await expect(btn).toBeVisible();
    await expect(btn).toHaveAttribute("aria-disabled", "true");
    await expect(btn).toContainText("Not yet supported");
    await expect(btn).toHaveAccessibleDescription(/.{20,}/);
    await btn.focus();
    await expect(btn).toBeFocused();
    const before = api.requests.length;
    await btn.click({ force: true });
    await page.waitForTimeout(150);
    expect(api.requests.filter((r) => r.method !== "GET").length, `${c.path} click must not POST`).toBe(0);
    expect(api.requests.length - before).toBe(0);
  }
});

test("Configuration Studio: edit → validate calls POST /api/configurations/validate (valid and invalid)", async ({ page }) => {
  const api = await installMockBackend(page);
  await page.goto("/configuration");
  await page.getByLabel("Retrieval strategy").selectOption("hybrid");
  await expect(page.getByLabel("BM25 weight")).toBeEnabled();
  await page.getByRole("button", { name: "Validate with backend" }).click();
  await expect(page.getByText("Valid configuration")).toBeVisible();
  await expect(page.getByText("Applying it would require re-indexing")).toBeVisible();
  const post = api.requests.find((r) => r.path === "/api/configurations/validate");
  expect(post?.body).toMatchObject({ values: { retrieval_strategy: "hybrid", chunk_size: 1000 } });
  await page.getByLabel("Chunk size").fill("100");
  await page.getByRole("button", { name: "Validate with backend" }).click();
  await expect(page.getByText("Invalid configuration")).toBeVisible();
  await expect(page.getByText(/chunk_size: 100 outside/)).toBeVisible();
});

test("Experiment Builder → Live: starts a study, discovers it, shows live trial progress, then completion", async ({ page }) => {
  const watch = await watchPage(page);
  const api = await installMockBackend(page);
  await page.goto("/experiments/new");
  await page.getByLabel("Study name").fill("e2e-run");
  await page.getByLabel("Max trials").fill("6");
  await page.getByRole("button", { name: "Start optimization" }).click();
  await expect(page).toHaveURL(/\/live$/);
  await expect(page.getByTestId("run-status")).toHaveText("running");
  // the POST body is the validated request
  await expect.poll(() => api.requests.find((r) => r.path === "/api/optimization/start")?.body).toMatchObject({ name: "e2e-run", algorithm: "tpe", mode: "quality_first", max_trials: 6, search_space: "demo", seed: 0 });
  // live progress is read from the real polling endpoints (evaluations → study → trials)
  await expect(page.getByRole("progressbar", { name: "Trials used" })).toBeVisible();
  await expect.poll(async () => Number(await page.getByRole("progressbar", { name: "Trials used" }).getAttribute("aria-valuenow"))).toBeGreaterThanOrEqual(2);
  await expect(page.getByRole("button", { name: /pause \/ resume \/ cancel/i })).toHaveAttribute("aria-disabled", "true");
  await expectNoOverflow(page);
  api.releaseStart();
  await expect(page.getByText("Study finished")).toBeVisible();
  await expect(page.getByTestId("run-status")).toHaveText("completed");
  await page.getByRole("link", { name: "Compare on holdout" }).click();
  await expect(page).toHaveURL(/\/compare\?study=live-study-0001/);
  expect(watch.problems, watch.problems.join("\n")).toEqual([]);
});

test("Experiment Builder: invalid input is blocked client-side with accessible errors (no request)", async ({ page }) => {
  const api = await installMockBackend(page);
  await page.goto("/experiments/new");
  await page.getByLabel("Max trials").fill("");
  await page.getByRole("button", { name: "Start optimization" }).click();
  await expect(page.getByLabel("Max trials")).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByRole("alert").filter({ hasText: /hard budget|required/i }).first()).toBeVisible();
  expect(api.count("POST", /optimization\/start/)).toBe(0);
  await page.getByLabel("Search algorithm").selectOption("nsga2");
  await expect(page.getByLabel("Optimization mode")).toBeDisabled();
  await expect(page.getByLabel("Metric")).toHaveCount(2);
  await page.getByLabel("Max trials").fill("999");
  await page.getByRole("button", { name: "Start optimization" }).click();
  await expect(page.getByText(/between 1 and 200/)).toBeVisible();
});

test("Demo mode pins the request and still calls the backend", async ({ page }) => {
  const api = await installMockBackend(page);
  await page.goto("/");
  await page.getByRole("switch", { name: "Demo mode" }).click();
  await expect(page.getByTestId("demo-banner")).toContainText("fetched live from the backend");
  await page.getByRole("button", { name: "Run deterministic demo study" }).click();
  await expect(page).toHaveURL(/\/live$/);
  await expect.poll(() => api.requests.find((r) => r.path === "/api/optimization/start")?.body).toEqual({
    name: "demo-tpe-seed0", algorithm: "tpe", mode: "quality_first", objectives: null, search_space: "demo", max_trials: 12, max_seconds: null, max_cost: null, patience: null, seed: 0, top_n_for_validation: 3,
  });
  // persists across reloads
  await page.reload();
  await expect(page.getByTestId("demo-banner")).toBeVisible();
  api.releaseStart();
});

test("Explorer: server-side sort/filter, detail dialog with focus management, Pareto tab", async ({ page }) => {
  const watch = await watchPage(page);
  const api = await installMockBackend(page);
  await page.goto(`/explorer?study=${NSGA_ID}`);
  const table = page.getByRole("region", { name: "Trials" });
  await expect(table.getByRole("row")).toHaveCount(load<{ items: unknown[] }>("trials-nsga2").items.length + 1);
  await page.getByLabel("Sort by").selectOption("score");
  await page.getByLabel("Order").selectOption("desc");
  await expect.poll(() => api.requests.some((r) => r.path.endsWith("/trials") && r.search.includes("sort=score") && r.search.includes("order=desc"))).toBe(true);
  const firstScore = Number(await table.getByRole("row").nth(1).getByRole("cell").nth(2).innerText());
  const secondScore = Number(await table.getByRole("row").nth(2).getByRole("cell").nth(2).innerText());
  expect(firstScore).toBeGreaterThanOrEqual(secondScore);

  const details = page.getByRole("button", { name: /details for trial/i }).first();
  await details.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Configuration");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(details).toBeFocused();

  await page.getByRole("tab", { name: "Pareto frontier" }).click();
  await expect(page.getByText("Strategy: pareto")).toBeVisible();
  await expect(page.getByRole("img", { name: /non-dominated trials plotted/ })).toBeVisible();
  await expectNoOverflow(page);
  expect(watch.problems, watch.problems.join("\n")).toEqual([]);
});

test("Explorer: unknown study id → clear 404 state; opening a valid id remembers it", async ({ page }) => {
  await installMockBackend(page);
  await page.goto("/explorer?study=does-not-exist");
  await expect(page.getByRole("alert").filter({ hasText: "does not exist on the connected backend" })).toBeVisible();
  await page.getByLabel("Open a study by id").fill(STUDY_ID);
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`study=${STUDY_ID}`));
  await expect(page.getByRole("region", { name: "Trials" })).toBeVisible();
  await page.goto("/");
  await expect(page.getByText(load<{ name: string }>("study").name)).toBeVisible(); // remembered in Recent studies
});

test("Comparison Studio: no holdout → empty state; with holdout → table, regression badges, only-significant filter", async ({ page }) => {
  await installMockBackend(page, { failComparison404: true });
  await page.goto(`/compare?study=${STUDY_ID}`);
  await expect(page.getByText("No holdout comparison for this study")).toBeVisible();
  const p2 = await page.context().newPage();
  await installMockBackend(p2);
  await p2.goto(`/compare?study=${STUDY_ID}`);
  const t = p2.getByRole("region", { name: "Holdout metric comparison" });
  await expect(t).toBeVisible();
  const total = await t.getByRole("row").count();
  await expect(t.getByText("regression", { exact: true }).first()).toBeVisible();
  await p2.getByLabel("Only statistically significant").check();
  expect(await t.getByRole("row").count()).toBeLessThan(total);
});

test("Recommendations: export requires an approver, then shows the backend's config and not-applied notice", async ({ page }) => {
  const api = await installMockBackend(page);
  await page.goto(`/recommendations?study=${STUDY_ID}`);
  await expect(page.getByTestId("verdict-text")).toContainText(load<{ verdict: { text: string } }>("report").verdict.text);
  await page.getByRole("button", { name: "Approve & export" }).click();
  await expect(page.getByText(/name is required/i)).toBeVisible();
  expect(api.count("POST", /export$/)).toBe(0);
  await page.getByLabel("Approved by").fill("E2E Reviewer");
  await page.getByLabel("Format").selectOption("json");
  await page.getByRole("button", { name: "Approve & export" }).click();
  await expect(page.getByText(/was not applied to any production system/)).toBeVisible();
  expect(api.requests.find((r) => r.path.endsWith("/export"))?.body).toEqual({ format: "json", approved_by: "E2E Reviewer" });
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: /Download JSON/ }).click();
  expect((await download).suggestedFilename()).toMatch(/^config-.*\.json$/);
});

test("Reports: print + JSON download of the fetched report", async ({ page }) => {
  await installMockBackend(page);
  await page.goto(`/reports?study=${STUDY_ID}`);
  await expect(page.getByTestId("report")).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download JSON" }).click();
  const d = await download;
  expect(d.suggestedFilename()).toBe(`report-${STUDY_ID}.json`);
  const { readFile } = await import("node:fs/promises");
  const saved = JSON.parse(await readFile((await d.path())!, "utf8"));
  expect(saved.study_id).toBe(STUDY_ID);
  expect(saved.verdict.level).toBe(load<{ verdict: { level: string } }>("report").verdict.level);
});

test("API key: sent as X-API-Key once saved; 401 explains how to fix", async ({ page }) => {
  const watch = await watchPage(page);
  const api = await installMockBackend(page, { requireKey: "s3cret" });
  await page.goto("/datasets");
  await expect(page.getByRole("alert").filter({ hasText: "API key required" })).toBeVisible();
  await page.getByRole("button", { name: /API key/ }).click();
  await page.getByLabel("X-API-Key").fill("s3cret");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("heading", { name: "Quality checks" })).toBeVisible();
  expect(api.requests.some((r) => r.path === "/api/datasets/demo/statistics" && r.headers["x-api-key"] === "s3cret")).toBe(true);
  // never persisted beyond the tab session
  expect(await page.evaluate(() => window.localStorage.getItem("ragoptima.apiKey.v1"))).toBeNull();
  // the dialog's scroll lock must not trip the strict CSP; the only tolerated noise is the browser logging the 401s
  expect(watch.problems.filter((p) => !/Failed to load resource.*401/i.test(p))).toEqual([]);
});

test("keyboard: skip link reaches main content; focus indicator is visible", async ({ page }) => {
  await installMockBackend(page);
  await page.goto("/applications");
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Skip to main content" });
  await expect(skip).toBeFocused();
  await expect(skip).toBeVisible();
  const outline = await skip.evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(outline).not.toBe("none");
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();
});

test("mobile navigation drawer (small screens) reaches every screen", async ({ page, isMobile }, info) => {
  test.skip(info.project.name !== "mobile-320", "drawer is only shown below the lg breakpoint");
  expect(isMobile).toBe(true);
  const watch = await watchPage(page);
  await installMockBackend(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Open navigation" }).click();
  const nav = page.getByRole("dialog").getByRole("navigation", { name: "Primary" });
  await expect(nav.getByRole("link")).toHaveCount(11);
  await nav.getByRole("link", { name: "Dataset Studio" }).click();
  await expect(page).toHaveURL(/\/datasets$/);
  await expect(page.getByRole("heading", { level: 1, name: "Dataset Studio" })).toBeVisible();
  await expectNoOverflow(page);
  expect(watch.problems, watch.problems.join("\n")).toEqual([]);
});

test("unknown route shows the not-found page", async ({ page }) => {
  await installMockBackend(page);
  const res = await page.goto("/nope");
  expect(res?.status()).toBe(404);
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
});

test("security headers: strict nonce CSP is served on every page", async ({ page }) => {
  await installMockBackend(page);
  const res = await page.goto("/");
  const csp = res!.headers()["content-security-policy"]!;
  expect(csp).toMatch(/script-src 'self' 'nonce-[^']+' 'strict-dynamic'/);
  expect(csp).not.toMatch(/unsafe-inline|unsafe-eval/);
  expect(csp).toContain("connect-src 'self' http://mock-backend.test:8000");
  expect(res!.headers()["x-content-type-options"]).toBe("nosniff");
  expect(res!.headers()["x-frame-options"]).toBe("DENY");
});
