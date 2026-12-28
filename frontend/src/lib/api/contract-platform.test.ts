import { describe, expect, it, vi } from "vitest";
import { fx } from "@/test/fixtures";
import { createApiClient } from "./client";
import { isMissingEndpoint, type ApiError } from "./errors";
import { Job, JobPage, StudyPage, jobActions, jobProgress, isTerminal } from "./schemas-platform";
import {
  ApplicationCapabilities,
  ApplicationPage,
  ApplicationRecord,
  ConfigurationDiff,
  ConfigurationPage,
  ConfigurationRecord,
  ConnectionTest,
  ConnectorTypes,
  ConstraintList,
  CustomParameterCreate,
  DatasetCasePage,
  DatasetImportResult,
  DatasetPage,
  DatasetQuality,
  DatasetVersions,
  RequestPreview,
  SearchSpacePage,
  SearchSpaceRecord,
  SearchSpaceVersions,
  SpecValidation,
} from "./schemas-catalog";
import { CompareRequest, ComparisonList, ImportanceAnalysis, PairedComparison, RecommendationsAnalysis, ReportAnalytics, SensitivityAnalysis } from "./schemas-analytics";

function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}
type Opts = Partial<Parameters<typeof createApiClient>[0]>;
const mk = (f: ReturnType<typeof vi.fn>, extra: Opts = {}) => createApiClient({ baseUrl: "http://api.test", fetchImpl: f as unknown as typeof fetch, ...extra });
const headersOf = (f: ReturnType<typeof vi.fn>, i = 0) => (f.mock.calls[i]![1] as RequestInit).headers as Record<string, string>;

describe("contract: merged-backend payloads (recorded) parse with the Zod schemas", () => {
  const cases: [string, { parse: (v: unknown) => unknown }, unknown][] = [
    ["applications list", ApplicationPage, fx.applicationsList],
    ["application created", ApplicationRecord, fx.applicationCreated],
    ["connector types", ConnectorTypes, fx.connectorTypes],
    ["connector validate", SpecValidation, fx.connectorValidateOk],
    ["connection test", ConnectionTest, fx.applicationTestConnection],
    ["connection test (demo)", ConnectionTest, fx.applicationDemoTestConnection],
    ["application capabilities", ApplicationCapabilities, fx.applicationCapabilities],
    ["application capabilities (live)", ApplicationCapabilities, fx.applicationCapabilitiesLive],
    ["request preview", RequestPreview, fx.applicationPreviewRequest],
    ["constraints", ConstraintList, fx.constraints],
    ["configurations list", ConfigurationPage, fx.configurationsList],
    ["configuration created", ConfigurationRecord, fx.configurationCreated],
    ["configuration derived", ConfigurationRecord, fx.configurationDerived],
    ["configuration diff", ConfigurationDiff, fx.configurationDiff],
    ["search spaces list", SearchSpacePage, fx.searchSpacesList],
    ["search space created", SearchSpaceRecord, fx.searchSpaceCreated],
    ["search space versions", SearchSpaceVersions, fx.searchSpaceVersions],
    ["datasets list", DatasetPage, fx.datasetsList],
    ["dataset import", DatasetImportResult, fx.datasetImport],
    ["dataset quality", DatasetQuality, fx.datasetQuality],
    ["dataset versions", DatasetVersions, fx.datasetVersions],
    ["dataset cases", DatasetCasePage, fx.datasetCases],
    ["jobs list", JobPage, fx.jobsList],
    ["job queued", Job, fx.jobQueued],
    ["job paused", Job, fx.jobPaused],
    ["job pausing", Job, fx.jobPausing],
    ["job cancelled", Job, fx.jobCancelled],
    ["job succeeded", Job, fx.jobSucceeded],
    ["studies list", StudyPage, fx.studiesList],
    ["studies list (recorded GET /api/optimization, registered targets)", StudyPage, fx.targetStudiesList],
    ["applications (registered)", ApplicationPage, fx.targetApplications],
    ["datasets (registered)", DatasetPage, fx.targetDatasets],
    ["dataset versions (2 versions)", DatasetVersions, fx.targetDatasetVersions],
    ["search spaces (linked + unlinked)", SearchSpacePage, fx.targetSearchSpaces],
    ["search-space versions (2 versions)", SearchSpaceVersions, fx.targetSearchSpaceVersions],
    ["application capabilities (registered)", ApplicationCapabilities, fx.targetApplicationCapabilities],
    ["job with registered targets", Job, fx.targetJobSucceeded],
    ["importance", ImportanceAnalysis, fx.anImportance],
    ["importance (insufficient)", ImportanceAnalysis, fx.anImportanceInsufficient],
    ["sensitivity", SensitivityAnalysis, fx.anSensitivity],
    ["recommendations", RecommendationsAnalysis, fx.anRecommendations],
    ["recommendations (insufficient)", RecommendationsAnalysis, fx.anRecommendationsInsufficient],
    ["comparison created", PairedComparison, fx.comparisonCreated],
    ["comparisons list", ComparisonList, fx.comparisonsList],
    ["analytics report", ReportAnalytics, fx.anReport],
  ];
  it.each(cases)("%s", (_n, schema, payload) => {
    expect(() => schema.parse(payload)).not.toThrow();
  });

  it("rejects a drifted job payload (required field missing)", () => {
    const { id: _id, ...noId } = fx.jobQueued;
    void _id;
    expect(() => Job.parse(noId)).toThrow();
  });

  it("validates the custom-parameter and comparison request bodies like the backend", () => {
    expect(CustomParameterCreate.safeParse({ id: "Bad Id", display_name: "x", category: "c", type: "int", default: 1 }).success).toBe(false);
    expect(CompareRequest.safeParse({ baseline_evaluation_id: "a", candidate_evaluation_id: "b", confidence: 1.5 }).success).toBe(false);
  });
});

describe("job state helpers", () => {
  const job = (status: string, control = "none") => Job.parse({ ...fx.jobQueued, status, display_status: status, control });
  it("derives legal controls from status", () => {
    expect(jobActions(job("queued"))).toMatchObject({ cancel: true });
    expect(jobActions(job("running"))).toMatchObject({ pause: true, cancel: true, resume: false });
    expect(jobActions(job("paused"))).toMatchObject({ resume: true, pause: false });
    expect(jobActions(job("succeeded"))).toEqual({ pause: false, resume: false, cancel: false });
    expect(isTerminal(job("cancelled"))).toBe(true);
    expect(isTerminal(job("running"))).toBe(false);
  });
  it("reads progress without inventing numbers", () => {
    expect(jobProgress(Job.parse({ ...fx.jobQueued, progress: {} }))).toEqual({ trials: null, best: null });
  });
});

describe("api client: platform headers and errors", () => {
  it("sends X-Tenant-ID and a fresh X-Request-ID, and reads them lazily", async () => {
    let tenant: string | null = null;
    const f = vi.fn(async () => json(fx.studiesList));
    const api = mk(f, { getTenant: () => tenant });
    tenant = "acme";
    await api.studies({ limit: 6, offset: 12 });
    await api.studies();
    expect((f.mock.calls[0] as unknown as [string])[0]).toBe("http://api.test/api/optimization?limit=6&offset=12");
    expect(headersOf(f)["X-Tenant-ID"]).toBe("acme");
    expect(headersOf(f)["X-Request-ID"]).toMatch(/\S{8,}/);
    expect(headersOf(f, 0)["X-Request-ID"]).not.toBe(headersOf(f, 1)["X-Request-ID"]);
  });

  it("omits the tenant and key headers when none are set", async () => {
    const f = vi.fn(async () => json(fx.studiesList));
    await mk(f).studies();
    expect(headersOf(f)["X-Tenant-ID"]).toBeUndefined();
    expect(headersOf(f)["X-API-Key"]).toBeUndefined();
  });

  it("sends the Idempotency-Key with a background job and POSTs JSON", async () => {
    const f = vi.fn(async () => json(fx.jobQueued, 202));
    await mk(f).submitJob({ algorithm: "tpe", max_trials: 5 } as never, "idem-1");
    const [url, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api.test/api/jobs/optimization");
    expect(init.method).toBe("POST");
    expect(headersOf(f)["Idempotency-Key"]).toBe("idem-1");
  });

  it("DELETE accepts an empty 204 answer", async () => {
    const f = vi.fn(async () => new Response(null, { status: 204 }));
    await expect(mk(f).deleteApplication("a/b")).resolves.toBeNull();
    expect((f.mock.calls[0] as unknown as [string])[0]).toBe("http://api.test/api/applications/a%2Fb");
    const [, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe("DELETE");
  });

  it("maps 401, 403 and 429 (with Retry-After)", async () => {
    const mkErr = async (status: number, code: string, message: string, h: Record<string, string> = {}) => {
      const f = vi.fn(async () => json({ error: { code, message } }, status, h));
      return (await mk(f).jobs().catch((e) => e)) as ApiError;
    };
    expect((await mkErr(401, "unauthorized", "missing or invalid X-API-Key")).isUnauthorized).toBe(true);
    expect((await mkErr(403, "forbidden", "role 'viewer' lacks permission 'run'")).isForbidden).toBe(true);
    const e429 = await mkErr(429, "rate_limited", "slow down", { "Retry-After": "7" });
    expect(e429.isRateLimited).toBe(true);
    expect(e429.retryAfterS).toBe(7);
  });

  it("recognises a backend without the endpoint (FastAPI's bare 404) but not a missing resource", async () => {
    const f = vi.fn(async () => json({ error: { code: "not_found", message: "Not Found" } }, 404));
    expect(isMissingEndpoint((await mk(f).studies().catch((e) => e)) as ApiError)).toBe(true);
    const f2 = vi.fn(async () => json({ error: { code: "not_found", message: "job 'x' not found" } }, 404));
    expect(isMissingEndpoint((await mk(f2).job("x").catch((e) => e)) as ApiError)).toBe(false);
  });

  it("keeps row-level import problems from a 422", async () => {
    const f = vi.fn(async () =>
      json({ error: { code: "invalid_dataset", message: "2 rows invalid", details: { errors: [{ row: 3, field: "ground_truth", message: "required" }] } } }, 422),
    );
    const err = (await mk(f).importDataset({ name: "x", format: "csv", content: "q" } as never).catch((e) => e)) as ApiError;
    expect(err.problems.join(" ")).toMatch(/row 3/);
  });

  it("lists studies from the documented GET /api/optimization and keeps using it", async () => {
    const f = vi.fn(async () => json(fx.targetStudiesList));
    const api = mk(f);
    const page = await api.studies({ limit: 20 });
    await api.studies({ limit: 20 });
    expect(f.mock.calls.map((c) => (c as unknown as [string])[0])).toEqual(["http://api.test/api/optimization?limit=20", "http://api.test/api/optimization?limit=20"]);
    expect(page.items[0]).toMatchObject({ application_id: expect.any(String), dataset_version: 1 });
  });

  it("falls back to the /api/studies alias once when the documented route is missing, and remembers it", async () => {
    const notFound = () => json({ error: { code: "not_found", message: "Not Found" } }, 404);
    const f = vi.fn(async (url: string) => (url.includes("/api/optimization") ? notFound() : json(fx.studiesList)));
    const api = mk(f as unknown as ReturnType<typeof vi.fn>);
    await api.studies();
    await api.studies();
    expect(f.mock.calls.map((c) => c[0])).toEqual(["http://api.test/api/optimization", "http://api.test/api/studies", "http://api.test/api/studies"]);
  });

  it("reports a missing endpoint (the original 404) when neither route exists, and other errors as they are", async () => {
    const notFound = () => json({ error: { code: "not_found", message: "Not Found" } }, 404);
    const none = mk(vi.fn(async () => notFound()));
    expect(isMissingEndpoint(await none.studies().catch((e) => e))).toBe(true);
    const denied = vi.fn(async () => json({ error: { code: "unauthorized", message: "missing or invalid X-API-Key" } }, 401));
    const err = (await mk(denied).studies().catch((e) => e)) as ApiError;
    expect(err.isUnauthorized).toBe(true);
    expect(denied).toHaveBeenCalledTimes(1); // a real answer is never retried on the alias
  });

  it("sends registered-target ids in a background job and a synchronous start, as plain JSON", async () => {
    const f = vi.fn(async () => json(fx.targetJobSucceeded, 202));
    const body = { name: "t", algorithm: "random", mode: "quality_first", objectives: null, search_space: "demo", max_trials: 3, max_seconds: null, max_cost: null, patience: null, seed: 1, top_n_for_validation: 3, application_id: "a", dataset_id: "d", dataset_version: 2, search_space_id: "s", search_space_version: 1 };
    await mk(f).submitJob(body as never, "k-1");
    const [, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toEqual(body);
    const g = vi.fn(async () => json(fx.targetStart));
    await mk(g).startOptimization(body as never);
    expect(JSON.parse((g.mock.calls[0] as unknown as [string, RequestInit])[1].body as string)).toEqual(body);
  });

  it("asks for a dataset's statistics at a pinned version", async () => {
    const f = vi.fn(async () => json(fx.datasetStatistics));
    await mk(f).datasetStats("ds/1", undefined, 2);
    expect((f.mock.calls[0] as unknown as [string])[0]).toBe("http://api.test/api/datasets/ds%2F1/statistics?version=2");
  });

  it("recorded refusals keep their code and message", async () => {
    for (const rec of [fx.targetErrSpaceMismatch, fx.targetErrBoth, fx.targetErrUnknownDataset, fx.targetErrVersionNeedsId, fx.targetErrUnknownDatasetVersion]) {
      const f = vi.fn(async () => json(rec, 422));
      const err = (await mk(f).startOptimization({} as never).catch((e) => e)) as ApiError;
      expect(err.code).toBe(rec.error.code);
      expect(err.message).toBe(rec.error.message);
    }
  });

  it("rejects a contract-drifted answer instead of rendering it", async () => {
    const f = vi.fn(async () => json({ total: "many", items: [] }));
    const err = (await mk(f).jobs().catch((e) => e)) as ApiError;
    expect(err.kind).toBe("contract");
  });
});
