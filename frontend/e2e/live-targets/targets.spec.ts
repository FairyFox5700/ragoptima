import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { expectNoOverflow, expectNoSeriousA11yViolations, expectTouchTargets, watchPage } from "../support/checks";

/**
 * LIVE registered-target smoke (see playwright.live-targets.config.ts): the current backend, the production UI via the
 * same-origin proxy and a local fake RAG. Every payload assertion is on the real request the browser sent; every state
 * assertion compares with what the API itself answers.
 */
const API = `http://127.0.0.1:${process.env.LIVE_API_PORT ?? 8790}`;
const FAKE = `http://127.0.0.1:${process.env.FAKE_RAG_PORT ?? 8791}`;
const RUN = Date.now().toString(36); // unique names: the data dir survives between runs

interface Seed {
  appA: { id: string; name: string };
  appB: { id: string; name: string };
  dataset: { id: string; name: string };
  linked: { id: string; name: string };
  free: { id: string; name: string };
  other: { id: string; name: string };
}
let seed: Seed;

const connector = {
  base_url: `${FAKE}/api`,
  request: { method: "POST", path: "/v1/query", question_path: "input.question", body_template: { options: {} } },
  response: {
    answer_path: "data.answer",
    documents_path: "data.sources",
    document: { id_path: "doc", text_path: "content", score_path: "sim" },
    citations_path: "data.citations",
    abstained_path: "data.abstained",
    latency_ms_path: "meta.latency_ms",
    input_tokens_path: "meta.usage.in",
    output_tokens_path: "meta.usage.out",
  },
  auth: { type: "none" },
  parameters: { top_k: { target: "body", path: "options.k" } },
  baseline_configuration: { top_k: 1 },
  health: { path: "/health" },
  timeouts: { connect_seconds: 2, read_seconds: 5, total_seconds: 10 },
  retries: { max_retries: 1, backoff_seconds: 0.01 },
};

const cases = Array.from({ length: 60 }, (_, i) => ({
  id: `q${i}`,
  question: `indemnity clause ${i} duties of party ${String.fromCharCode(65 + (i % 26))}${i} under schedule ${i * 7}`,
  expected_answer: `answer ${i}`,
  expected_document_ids: [`doc-${i}`],
  category: `cat${i % 3}`,
}));

async function post<T = any>(request: APIRequestContext, path: string, data: unknown, headers: Record<string, string> = {}): Promise<T> {
  const res = await request.post(`${API}${path}`, { data, headers });
  expect(res.ok(), `POST ${path} -> ${res.status()} ${await res.text()}`).toBe(true);
  return (await res.json()) as T;
}
async function get<T = any>(request: APIRequestContext, path: string): Promise<T> {
  const res = await request.get(`${API}${path}`);
  expect(res.ok(), `GET ${path} -> ${res.status()}`).toBe(true);
  return (await res.json()) as T;
}

async function clean(page: Page, watch: Awaited<ReturnType<typeof watchPage>>) {
  await page.mouse.move(1, 1); // keep a chart tooltip (rendered on hover) out of the contrast audit
  await page.waitForLoadState("networkidle");
  await expectNoOverflow(page);
  await expectTouchTargets(page);
  expect(watch.problems, watch.problems.join("\n")).toEqual([]);
  await expectNoSeriousA11yViolations(page);
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async ({ playwright }) => {
  const request = await playwright.request.newContext();
  const key = `${RUN}-${test.info().project.name}`;
  const mkApp = (name: string) => post(request, "/api/applications", { name: `${name}-${key}`, type: "blackbox_http", description: "live smoke fixture", spec: connector });
  const appA = await mkApp("rag-a");
  const appB = await mkApp("rag-b");
  const dataset = await post(request, "/api/datasets", { name: `contracts-${key}`, cases });
  await post(request, `/api/datasets/${dataset.id}/versions`, { add_cases: [{ question: "extra clause 999 question?", expected_answer: "extra" }], note: "add one case" });
  const space = (name: string, application_id: string | null, max: number) => ({ name: `${name}-${key}`, description: name, application_id, definition: { parameters: { top_k: { minimum: 1, maximum: max } } } });
  const linked = await post(request, "/api/search-spaces", space("linked-a", appA.id, 8));
  const upd = await request.put(`${API}/api/search-spaces/${linked.id}`, { data: { definition: { parameters: { top_k: { minimum: 2, maximum: 6 } } }, note: "narrower" } });
  expect(upd.ok(), `PUT search space -> ${upd.status()}`).toBe(true);
  const free = await post(request, "/api/search-spaces", space("free", null, 4));
  const other = await post(request, "/api/search-spaces", space("linked-b", appB.id, 4));
  seed = { appA, appB, dataset, linked, free, other };
  await request.dispose();
});

test("registered targets are listed from the real catalog and filtered by application", async ({ page, request }) => {
  const watch = await watchPage(page);
  const apps = page.waitForResponse((r) => r.url().includes("/backend/api/applications") && r.request().method() === "GET");
  await page.goto("/experiments/new");
  expect((await apps).ok()).toBe(true);
  await expect(page.getByLabel("Application")).toBeEnabled();
  await expect(page.getByTestId("target-summary")).toContainText("built-in demo application · built-in demo dataset · built-in demo search space");

  await page.getByLabel("Application").selectOption(seed.appA.id);
  await expect(page.getByTestId("target-app-details")).toContainText("top_k");
  await page.getByLabel("Dataset", { exact: true }).selectOption(seed.dataset.id);
  const versions = await get<{ items: { version: number }[] }>(request, `/api/datasets/${seed.dataset.id}/versions`);
  expect(versions.items.length).toBe(2);
  await expect(page.getByLabel("Dataset version")).toHaveValue("2"); // the current version is pinned explicitly
  await expect(page.getByLabel("Dataset version").locator("option")).toHaveCount(versions.items.length + 1);
  await expect(page.getByTestId("target-dataset-details")).toContainText("holdout");
  await expect(page.getByText(/Versions are immutable/)).toBeVisible();

  await page.getByLabel("Search space", { exact: true }).selectOption("saved");
  const picker = page.getByLabel("Saved search space", { exact: true });
  await expect(picker.locator("option", { hasText: seed.linked.name })).toHaveCount(1);
  await expect(picker.locator("option", { hasText: seed.free.name })).toHaveCount(1);
  await expect(picker.locator("option", { hasText: seed.other.name })).toHaveCount(0); // linked to the other application
  await picker.selectOption(seed.linked.id);
  await expect(page.getByLabel("Search-space version")).toHaveValue("2");
  await clean(page, watch);
});

test("background job: the real POST carries the registered targets and pinned versions, and the study ran on them", async ({ page, request }) => {
  const watch = await watchPage(page);
  await page.goto("/experiments/new");
  await expect(page.getByLabel("Application")).toBeEnabled();
  await page.getByLabel("Application").selectOption(seed.appA.id);
  await page.getByLabel("Dataset", { exact: true }).selectOption(seed.dataset.id);
  await page.getByLabel("Dataset version").selectOption("1"); // pin the OLD version although v2 is current
  await page.getByLabel("Search space", { exact: true }).selectOption("saved");
  await page.getByLabel("Saved search space", { exact: true }).selectOption(seed.linked.id);
  await page.getByLabel("Search-space version").selectOption("1");
  await page.getByLabel("Study name").fill(`live-job-${RUN}`);
  await page.getByLabel("Search algorithm").selectOption("random");
  await page.getByLabel("Max trials").fill("2");

  const req = page.waitForRequest((r) => r.url().includes("/backend/api/jobs/optimization") && r.method() === "POST");
  await page.getByRole("button", { name: "Run in background" }).click();
  const sent = await req;
  expect(sent.headers()["idempotency-key"]).toMatch(/\S{8,}/);
  expect(sent.postDataJSON()).toMatchObject({
    name: `live-job-${RUN}`,
    algorithm: "random",
    max_trials: 2,
    search_space: "demo",
    application_id: seed.appA.id,
    dataset_id: seed.dataset.id,
    dataset_version: 1,
    search_space_id: seed.linked.id,
    search_space_version: 1,
  });
  await expect(page).toHaveURL(/\/live\?job=/);
  const jobId = new URL(page.url()).searchParams.get("job")!;

  // the job runs against the fake RAG: wait for it (2 trials: seconds), never longer than a couple of minutes
  let job: any;
  for (let i = 0; i < 120; i++) {
    job = await get(request, `/api/jobs/${jobId}`);
    if (["succeeded", "failed", "cancelled"].includes(job.status)) break;
    await page.waitForTimeout(1000);
  }
  if (!["succeeded", "failed", "cancelled"].includes(job.status)) {
    await request.post(`${API}/api/jobs/${jobId}/cancel`);
    throw new Error(`job did not finish in 120 s: ${JSON.stringify(job)}`);
  }
  expect(job.status, JSON.stringify(job.error ?? job)).toBe("succeeded");
  const study = await get(request, `/api/optimization/${job.study_id}`);
  expect(study.simulated).toBe(false);
  const resolved = study.spec?.resolved ?? {};
  expect(JSON.stringify(resolved)).toContain(seed.appA.id);
  expect(resolved.dataset_version ?? resolved.dataset?.version).toBe(1); // pinned, not the current v2
  expect(resolved.search_space_version ?? resolved.search_space?.version).toBe(1);
  await expect(page.getByTestId("job-status")).toHaveText("succeeded");
  await clean(page, watch);
});

test("synchronous start: the real POST carries the same fields", async ({ page, request }) => {
  const watch = await watchPage(page);
  await page.goto("/experiments/new");
  await expect(page.getByLabel("Application")).toBeEnabled();
  await page.getByLabel("Application").selectOption(seed.appA.id);
  await page.getByLabel("Dataset", { exact: true }).selectOption(seed.dataset.id); // current version (2), pinned explicitly
  // a registered application is never run on the built-in demo space (the real backend answers 400): use a saved one
  await expect(page.getByLabel("Search space", { exact: true })).toHaveValue("custom");
  await page.getByLabel("Search space", { exact: true }).selectOption("saved");
  await page.getByLabel("Saved search space", { exact: true }).selectOption(seed.free.id);
  await page.getByLabel("Study name").fill(`live-sync-${RUN}`);
  await page.getByLabel("Search algorithm").selectOption("random");
  await page.getByLabel("Max trials").fill("2");
  const req = page.waitForRequest((r) => r.url().includes("/backend/api/optimization/start") && r.method() === "POST");
  await page.getByRole("button", { name: "Start optimization" }).click();
  const sent = await req;
  const body = sent.postDataJSON();
  expect(body).toMatchObject({ name: `live-sync-${RUN}`, application_id: seed.appA.id, dataset_id: seed.dataset.id, dataset_version: 2, search_space: "demo", search_space_id: seed.free.id, search_space_version: 1 });
  await expect(page.getByText("Study finished")).toBeVisible({ timeout: 150_000 });
  const list = await get<{ items: { name: string; application_id: string | null; dataset_version: number | null }[] }>(request, "/api/optimization?limit=50");
  const mine = list.items.find((s) => s.name === `live-sync-${RUN}`);
  expect(mine?.application_id).toBe(seed.appA.id);
  expect(mine?.dataset_version).toBe(2);
  await clean(page, watch);
});

test("studies list: the UI uses the documented GET /api/optimization and shows each study's targets", async ({ page, request }) => {
  const watch = await watchPage(page);
  const seen: string[] = [];
  page.on("request", (r) => {
    const p = new URL(r.url()).pathname;
    if (p === "/backend/api/optimization" || p === "/backend/api/studies") seen.push(`${r.method()} ${p}`);
  });
  const res = page.waitForResponse((r) => new URL(r.url()).pathname === "/backend/api/optimization" && r.request().method() === "GET");
  await page.goto("/");
  expect((await res).status()).toBe(200);
  expect(seen).not.toContain("GET /backend/api/studies");
  const api = await get<{ total: number; items: { id: string; application_id: string | null }[] }>(request, "/api/optimization?limit=6");
  const items = page.getByRole("list", { name: "Studies" }).getByRole("listitem");
  await expect(items).toHaveCount(Math.min(api.total, 6));
  const registered = api.items.filter((s) => s.application_id).length;
  expect(registered).toBeGreaterThanOrEqual(2);
  await expect(page.getByTestId("study-target").filter({ hasText: "registered application" })).toHaveCount(registered);
  await clean(page, watch);
});
