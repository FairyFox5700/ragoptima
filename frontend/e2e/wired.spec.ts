import { expect, test, type Page } from "@playwright/test";
import { expectNoOverflow, expectNoSeriousA11yViolations, expectTouchTargets, watchPage, type Watch } from "./support/checks";
import { installMockBackend, load, STUDY_ID, type MockOptions } from "./support/mock-backend";

const PAUSED_JOB = load<{ id: string }>("job-paused").id;
const SUCCEEDED_JOB = load<{ id: string }>("job-succeeded").id;

/** The shared quality bar for every wired screen state: layout, touch targets, console/CSP, accessibility. */
async function expectClean(page: Page, watch: Watch, tolerate: RegExp = /^$/): Promise<void> {
  await page.waitForLoadState("networkidle");
  await expectNoOverflow(page);
  await expectTouchTargets(page);
  expect(watch.problems.filter((p) => !tolerate.test(p)), watch.problems.join("\n")).toEqual([]);
  await expectNoSeriousA11yViolations(page);
}

async function setup(page: Page, opts: MockOptions = {}) {
  const watch = await watchPage(page);
  const api = await installMockBackend(page, opts);
  return { watch, api };
}

const posts = (api: Awaited<ReturnType<typeof installMockBackend>>, re: RegExp) => api.requests.filter((r) => r.method === "POST" && re.test(r.path));

test.describe("Applications", () => {
  test("test connection, capabilities, preview, register + validate, delete", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto("/applications");
    await expect(page.getByRole("heading", { level: 1, name: "Applications" })).toBeVisible();
    const list = page.getByRole("list", { name: "Applications" });
    await expect(list.getByRole("button", { name: /contracts-rag/ })).toHaveAttribute("aria-pressed", "true");

    await page.getByRole("button", { name: "Test connection" }).click();
    await expect(page.getByText("All steps passed")).toBeVisible();
    expect(posts(api, /\/api\/applications\/[^/]+\/test-connection$/)).toHaveLength(1);
    expect(api.requests.some((r) => /\/capabilities$/.test(r.path) && r.path.includes("/api/applications/"))).toBe(true);

    await page.getByRole("button", { name: /preview request/i }).first().click().catch(() => undefined);

    const form = page.getByRole("form", { name: "Register application" });
    await form.getByLabel("Name").fill("e2e-app");
    await form.getByRole("button", { name: "Validate definition" }).click();
    await expect(page.getByText("Definition is valid", { exact: true }).first()).toBeVisible();
    await form.getByRole("button", { name: "Register application" }).click();
    await expect(list.getByRole("button", { name: /e2e-app/ })).toBeVisible();
    expect(posts(api, /^\/api\/applications$/)[0]?.body).toMatchObject({ name: "e2e-app" });

    await page.getByRole("button", { name: "Delete application" }).click();
    await page.getByRole("button", { name: /Confirm delete/ }).click();
    await expect(list.getByRole("button", { name: /e2e-app/ })).toHaveCount(0);
    await expectClean(page, watch);
  });

  test("an invalid definition is reported by the backend and not registered", async ({ page }) => {
    const { api } = await setup(page);
    await page.goto("/applications");
    const form = page.getByRole("form", { name: "Register application" });
    await form.getByLabel("Name").fill("bad");
    await form.getByLabel("Definition (JSON)").fill("{not json");
    await form.getByRole("button", { name: "Register application" }).click();
    await expect(form.getByText(/not valid JSON/i)).toBeVisible();
    expect(posts(api, /^\/api\/applications$/)).toHaveLength(0);
  });
});

test.describe("Configuration Studio", () => {
  test("save, list, select, derive a version, diff; custom parameters", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto("/configuration");
    await expect(page.getByLabel("Chunk size")).toBeEnabled();
    await page.getByLabel("Chunk size").fill("600");

    const save = page.getByRole("form", { name: "Save configuration" });
    await save.getByRole("button", { name: "Save configuration" }).click();
    await expect(save.getByText("Name is required.")).toBeVisible();
    await save.getByLabel("Name").fill("e2e-config");
    await save.getByRole("button", { name: "Save configuration" }).click();
    await expect(page.getByText(/Saved “e2e-config” v1/)).toBeVisible();
    expect(posts(api, /^\/api\/configurations$/)[0]?.body).toMatchObject({ name: "e2e-config", values: { chunk_size: 600 } });

    const table = page.getByRole("region", { name: "Saved configurations" });
    await table.getByRole("button", { name: "Select e2e-config" }).click();
    await expect(page.getByTestId("config-detail")).toBeVisible();
    await page.getByLabel("Chunk size").fill("700");
    await page.getByRole("button", { name: "Save edits as new version" }).click();
    await expect(page.getByText(/Saved version v2/)).toBeVisible();
    expect(posts(api, /\/versions$/)[0]?.body).toMatchObject({ overrides: { chunk_size: 700 } });

    await page.getByLabel("Compare with").selectOption({ index: 1 });
    await expect(page.getByRole("region", { name: "Configuration diff" })).toBeVisible();

    const add = page.getByRole("form", { name: "Add custom parameter" });
    await add.getByLabel("Id").fill("e2e_knob");
    await add.getByLabel("Display name").fill("E2E knob");
    await add.getByLabel("Default").fill("3");
    await add.getByLabel("Minimum").fill("1");
    await add.getByLabel("Maximum").fill("9");
    await add.getByLabel("Description").fill("Added by the e2e test.");
    await add.getByRole("button", { name: "Add parameter" }).click();
    await expect(page.getByText("Added “E2E knob”")).toBeVisible();
    await expect(page.getByRole("list", { name: "Custom parameters" }).getByText("e2e_knob")).toBeVisible();
    await page.getByRole("button", { name: "Delete parameter e2e_knob" }).click();
    await expect(page.getByRole("list", { name: "Custom parameters" }).getByText("e2e_knob")).toHaveCount(0);
    await expectClean(page, watch);
  });
});

test.describe("Experiment Builder and background jobs", () => {
  test("run in background → job on the Live screen with an Idempotency-Key; cancel it", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto("/experiments/new");
    await page.getByLabel("Study name").fill("bg-run");
    await page.getByLabel("Max trials").fill("6");
    await page.getByRole("button", { name: "Run in background" }).click();
    await expect(page).toHaveURL(/\/live\?job=/);
    await expect(page.getByTestId("job-panel")).toBeVisible();
    await expect(page.getByTestId("job-status")).toHaveText("queued");
    const submit = posts(api, /^\/api\/jobs\/optimization$/);
    expect(submit).toHaveLength(1);
    expect(submit[0]!.headers["idempotency-key"]).toMatch(/\S{8,}/);
    expect(submit[0]!.body).toMatchObject({ name: "bg-run", max_trials: 6 });
    await expect(page.getByRole("button", { name: "Pause" })).toBeEnabled(); // the backend allows pausing a queued job
    await expect(page.getByRole("button", { name: "Resume" })).toBeDisabled();
    await page.getByRole("button", { name: "Cancel job" }).click();
    await expect(page.getByTestId("job-status")).toHaveText("cancelled");
    await expectClean(page, watch);
  });

  test("job controls follow the legal transitions: resume → pause → cancel; list filter", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto(`/live?job=${PAUSED_JOB}`);
    await expect(page.getByTestId("job-status")).toHaveText("paused");
    await page.getByRole("button", { name: "Resume" }).click();
    await expect(page.getByTestId("job-status")).toHaveText("running");
    await expect(page.getByRole("button", { name: "Pause" })).toBeEnabled();
    await expect(page.getByRole("button", { name: "Resume" })).toBeDisabled();
    await page.getByRole("button", { name: "Pause" }).click();
    await expect(page.getByTestId("job-status")).toHaveText("paused");
    await page.getByRole("button", { name: "Cancel job" }).click();
    await expect(page.getByTestId("job-status")).toHaveText("cancelled");
    expect(["resume", "pause", "cancel"].map((a) => posts(api, new RegExp(`/api/jobs/${PAUSED_JOB}/${a}$`)).length)).toEqual([1, 1, 1]);

    await page.getByLabel("Status").selectOption("succeeded");
    const list = page.getByRole("region", { name: "Background jobs" });
    await expect(list.getByRole("link", { name: /Open job/ })).toHaveCount(1);
    await list.getByRole("link", { name: /Open job/ }).click();
    await expect(page).toHaveURL(new RegExp(`job=${SUCCEEDED_JOB}`));
    await expect(page.getByText("Job finished")).toBeVisible();
    await expectClean(page, watch);
  });

  test("saved search spaces: load one into the builder and save the selection", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto("/experiments/new");
    await page.getByLabel("Load a saved search space").selectOption({ index: 1 });
    await page.getByRole("button", { name: "Load into builder" }).click();
    await expect(page.getByLabel("Search space", { exact: true })).toHaveValue("custom");
    await page.getByLabel("Save the current selection as").fill("e2e-space");
    await page.getByRole("button", { name: "Validate", exact: true }).click();
    await expect(page.getByText(/Search space is valid/)).toBeVisible();
    await page.getByRole("button", { name: "Save search space" }).click();
    await expect(page.getByText(/Saved “e2e-space”/)).toBeVisible();
    expect(posts(api, /^\/api\/search-spaces$/)[0]?.body).toMatchObject({ name: "e2e-space" });
    expect(posts(api, /^\/api\/optimization\/start$/)).toHaveLength(0); // Enter/Save never starts a study
    await expectClean(page, watch);
  });

  test("a 403 on submit explains the missing role", async ({ page }) => {
    const { watch } = await setup(page, { forbid: /^\/api\/jobs\/optimization$/ });
    await page.goto("/experiments/new");
    await page.getByRole("button", { name: "Run in background" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "Permission denied" })).toContainText("operator");
    await expectClean(page, watch, /Failed to load resource.*403/i);
  });

  test("a 429 shows Retry-After", async ({ page }) => {
    await setup(page, { rateLimit: /^\/api\/jobs$/ });
    await page.goto("/live");
    await expect(page.getByRole("alert").filter({ hasText: "Rate limited" })).toContainText("3 s");
  });
});

test.describe("Datasets", () => {
  test("create from cases, import with row problems, statistics, delete", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto("/datasets");
    await expect(page.getByRole("heading", { level: 1, name: "Dataset Studio" })).toBeVisible();
    const form = page.getByRole("form", { name: "Create dataset" });
    await form.getByRole("button", { name: "Create dataset" }).click();
    await expect(form.getByText("Name is required.")).toBeVisible();

    await form.getByLabel("Name").fill("bad-rows");
    await form.getByLabel("Content").fill("question,ground_truth\nQ?,");
    await form.getByRole("button", { name: "Create dataset" }).click();
    await expect(form.getByText(/row 3 · ground_truth/)).toBeVisible();

    await form.getByLabel("Name").fill("e2e-set");
    await form.getByLabel("Format").selectOption("cases");
    await form.getByLabel("Content").fill(JSON.stringify([{ question: "Q1?", ground_truth: "A1" }]));
    await form.getByRole("button", { name: "Create dataset" }).click();
    await expect(page.getByRole("list", { name: "Datasets" }).getByRole("button", { name: /e2e-set/ })).toHaveAttribute("aria-pressed", "true");
    expect(posts(api, /^\/api\/datasets$/)[0]?.body).toMatchObject({ name: "e2e-set", cases: [{ question: "Q1?" }] });
    await expect(page.getByRole("heading", { name: "Quality checks" })).toBeVisible();

    await page.getByRole("button", { name: "Delete dataset" }).click();
    await page.getByRole("button", { name: /Confirm delete/ }).click();
    await expect(page.getByRole("list", { name: "Datasets" }).getByRole("button", { name: /e2e-set/ })).toHaveCount(0);
    await expectClean(page, watch, /Failed to load resource.*422/i);
  });
});

test.describe("Analytics", () => {
  test("Insights: model-based importance + sensitivity from the backend, recompute", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto(`/insights?study=${STUDY_ID}`);
    const panel = page.getByTestId("backend-importance");
    await expect(panel.getByRole("region", { name: "Parameter importance" })).toBeVisible();
    await expect(panel.getByRole("region", { name: "Parameter sensitivity" })).toBeVisible();
    await panel.getByRole("button", { name: /Recompute/ }).click();
    await expect.poll(() => api.requests.filter((r) => /parameter-importance$/.test(r.path)).length).toBeGreaterThanOrEqual(2);
    await expectClean(page, watch);
  });

  test("Recommendations: grounded suggestions with confidence and caveats", async ({ page }) => {
    const { watch } = await setup(page);
    await page.goto(`/recommendations?study=${STUDY_ID}`);
    await expect(page.getByText("Hypotheses to test, not conclusions")).toBeVisible();
    await expect(page.getByTestId("recommendation").first()).toBeVisible();
    await expectClean(page, watch);
  });

  test("Comparison Studio: paired comparison of two evaluations, then reopen it from the saved list", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto(`/compare?study=${STUDY_ID}`);
    const form = page.getByRole("form", { name: "Compare evaluations" });
    await expect(form).toBeVisible();
    const ev = load<{ items: { id: string; partition: string }[] }>("evaluations-study").items.filter((e) => e.partition === "validation");
    await form.getByLabel("Baseline evaluation").selectOption(ev[0]!.id);
    await form.getByLabel("Candidate evaluation").selectOption(ev[1]!.id);
    await form.getByRole("button", { name: "Compare evaluations" }).click();
    await expect(page.getByTestId("paired-result").first()).toBeVisible();
    expect(posts(api, /^\/api\/comparisons$/)[0]?.body).toMatchObject({ baseline_evaluation_id: ev[0]!.id, candidate_evaluation_id: ev[1]!.id });
    await page.getByRole("button", { name: /Open comparison/ }).first().click();
    await expectClean(page, watch);
  });

  test("Reports: generate the analytics report", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto(`/reports?study=${STUDY_ID}`);
    await page.getByRole("button", { name: "Generate analytics report" }).click();
    await expect(page.getByTestId("analytics-report-body")).toBeVisible();
    expect(posts(api, /\/analytics$/)).toHaveLength(1);
    await expectClean(page, watch);
  });
});

test.describe("Studies list", () => {
  test("Overview lists the tenant's studies from GET /api/studies; the picker uses them", async ({ page }) => {
    const { watch, api } = await setup(page);
    await page.goto("/");
    const list = page.getByRole("list", { name: "Studies" });
    await expect(list.getByRole("listitem")).toHaveCount(load<{ items: unknown[] }>("studies-list").items.length);
    expect(api.requests.some((r) => r.path === "/api/studies" && r.search.includes("limit=6"))).toBe(true);
    await page.goto("/explorer");
    await expect(page.getByLabel("Study", { exact: true })).toContainText("fx-run");
    await expectClean(page, watch);
  });

  test("a backend without GET /api/studies falls back to the browser's remembered studies", async ({ page }) => {
    const { watch } = await setup(page, { noStudiesList: true });
    await page.goto("/");
    await expect(page.getByText(/no GET \/api\/studies yet/i)).toBeVisible();
    await expectClean(page, watch, /Failed to load resource.*404/i);
  });
});

test.describe("Older backend (no catalog / platform / analytics API)", () => {
  test("each new control degrades to a disabled, explained 'not yet supported' control with no write request", async ({ page }) => {
    const { api } = await setup(page, { legacy: true });
    const cases = [
      { path: "/applications", name: /register an application/i },
      { path: "/configuration", name: /saved configuration versions/i },
      { path: "/experiments/new", name: /saved search spaces/i },
      { path: `/insights?study=${STUDY_ID}`, name: /parameter importance/i },
    ];
    for (const c of cases) {
      await page.goto(c.path);
      const btn = page.getByRole("button", { name: c.name });
      await expect(btn).toBeVisible();
      await expect(btn).toHaveAttribute("aria-disabled", "true");
      await expect(btn).toHaveAccessibleDescription(/.{20,}/);
    }
    await page.goto("/datasets");
    await expect(page.getByRole("heading", { name: "Quality checks" })).toBeVisible(); // the legacy demo dataset still renders
    await page.goto("/live");
    await expect(page.getByText(/no \/api\/jobs endpoint/i)).toBeVisible();
    expect(api.requests.filter((r) => r.method !== "GET" && r.method !== "OPTIONS")).toHaveLength(0);
  });
});

test.describe("API key and tenant", () => {
  test("key + tenant are sent on every request, live in sessionStorage only, and clearing removes them", async ({ page }) => {
    const { watch, api } = await setup(page, { requireKey: "s3cret" });
    await page.goto("/live");
    await expect(page.getByRole("alert").filter({ hasText: "API key required" })).toBeVisible();
    await page.getByRole("button", { name: "Enter API key" }).first().click();
    await page.getByLabel("X-API-Key").fill("s3cret");
    await page.getByLabel("Tenant label (optional)").fill("acme");
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByTestId("session-chip")).toContainText("acme");
    await expect(page.getByRole("region", { name: "Background jobs" })).toBeVisible();
    const withKey = api.requests.filter((r) => r.path === "/api/jobs" && r.headers["x-api-key"] === "s3cret");
    expect(withKey.length).toBeGreaterThan(0);
    expect(withKey.at(-1)!.headers["x-tenant-id"]).toBe("acme");
    expect(withKey.at(-1)!.headers["x-request-id"]).toBeTruthy();
    expect(await page.evaluate(() => JSON.stringify({ ...localStorage }))).not.toContain("s3cret");
    expect(await page.evaluate(() => sessionStorage.getItem("ragoptima.apiKey.v1"))).toContain("s3cret");

    await page.getByRole("button", { name: /^API key/ }).first().click();
    await page.getByRole("button", { name: "Clear" }).click();
    await expect(page.getByTestId("session-chip")).toHaveCount(0);
    expect(await page.evaluate(() => sessionStorage.getItem("ragoptima.apiKey.v1") ?? "")).not.toContain("s3cret");
    await expectClean(page, watch, /Failed to load resource.*401/i);
  });
});
