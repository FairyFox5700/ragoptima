import { z } from "zod";
import { ApiError, contractError, isMissingEndpoint } from "./errors";
import type { ExportRequest, JobRequest, StartRequest } from "./schemas";
import {
  BestTrials,
  Capabilities,
  Comparison,
  DatasetStats,
  Evaluation,
  EvaluationList,
  ErrorEnvelope,
  ExportResult,
  Health,
  OptimizationResult,
  Parameter,
  ParameterList,
  Pareto,
  Report,
  Study,
  TrialPage,
  ValidateResponse,
  type ConfigValues,
} from "./schemas";
import {
  ApplicationCapabilities,
  ApplicationPage,
  ApplicationRecord,
  ConfigurationDiff,
  ConfigurationHistory,
  ConfigurationPage,
  ConfigurationRecord,
  ConnectionTest,
  ConnectorTypes,
  ConstraintList,
  DatasetCasePage,
  DatasetImportResult,
  DatasetPage,
  DatasetQuality,
  DatasetRecord,
  DatasetVersions,
  RequestPreview,
  SearchSpaceAnalysis,
  SearchSpacePage,
  SearchSpaceRecord,
  SearchSpaceVersions,
  SpecValidation,
  type ApplicationCreate,
  type ConfigurationCreate,
  type CustomParameterCreate,
  type DatasetCreate,
  type DatasetImport,
  type SearchSpaceCreate,
} from "./schemas-catalog";
import { Job, JobPage, StudyPage } from "./schemas-platform";
import {
  ComparisonList,
  ImportanceAnalysis,
  PairedComparison,
  RecommendationsAnalysis,
  ReportAnalytics,
  SensitivityAnalysis,
  type AnalysisQuery,
  type CompareRequest,
} from "./schemas-analytics";
export interface ApiClientOptions {
  baseUrl: string;
  /** Optional X-API-Key (platform API key or the legacy `--api-key`). Read lazily so it can change at runtime. */
  getApiKey?: () => string | null;
  /**
   * Optional tenant label sent as `X-Tenant-ID`. Informational for gateways/logs: the backend derives the
   * tenant from the key and never from a header (docs/API.md), so this cannot be used to reach another tenant.
   */
  getTenant?: () => string | null;
  fetchImpl?: typeof fetch;
  /** Default request timeout in ms (the synchronous optimization endpoint overrides it). */
  timeoutMs?: number;
}

export interface TrialQuery {
  limit?: number;
  offset?: number;
  sort?: "number" | "score" | "cost" | "created_at";
  order?: "asc" | "desc";
  state?: "complete" | "failed";
}

export interface RequestOptions {
  signal?: AbortSignal;
  timeoutMs?: number;
}

export interface PageQuery {
  limit?: number;
  offset?: number;
}

const DEFAULT_TIMEOUT = 30_000;
/** POST /api/optimization/start is synchronous (up to 200 trials); give it a generous ceiling. */
export const OPTIMIZATION_TIMEOUT = 30 * 60_000;
/** Analyses are computed on first request (bootstrap + permutation tests). */
const ANALYSIS_TIMEOUT = 120_000;

export type ApiClient = ReturnType<typeof createApiClient>;

type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
type Query = Record<string, string | number | boolean | undefined | null>;

/** One line for an element of `error.details.errors` (strings, or `{row, field, message}` dataset row problems). */
export function problemText(p: unknown): string {
  if (typeof p === "string") return p;
  if (typeof p === "object" && p !== null) {
    const o = p as { row?: unknown; field?: unknown; message?: unknown };
    if (typeof o.message === "string") {
      const where = [o.row !== undefined && o.row !== null ? `row ${String(o.row)}` : null, typeof o.field === "string" ? o.field : null].filter(Boolean).join(" · ");
      return where ? `${where}: ${o.message}` : o.message;
    }
  }
  return JSON.stringify(p);
}

function newRequestId(): string | null {
  try {
    return globalThis.crypto?.randomUUID?.() ?? null;
  } catch {
    return null;
  }
}

export function createApiClient(opts: ApiClientOptions) {
  const base = opts.baseUrl.replace(/\/+$/, "");
  const doFetch: typeof fetch = (...args) => (opts.fetchImpl ?? globalThis.fetch)(...args);

  async function request<S extends z.ZodType>(
    method: Method,
    path: string,
    schema: S,
    init: { body?: unknown; query?: Query; headers?: Record<string, string> } & RequestOptions = {},
  ): Promise<z.infer<S>> {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(init.query ?? {})) if (v !== undefined && v !== null) qs.set(k, String(v));
    const url = `${base}${path}${qs.size > 0 ? `?${qs.toString()}` : ""}`;
    const headers: Record<string, string> = { Accept: "application/json", ...init.headers };
    if (init.body !== undefined) headers["Content-Type"] = "application/json";
    const key = opts.getApiKey?.();
    if (key) headers["X-API-Key"] = key;
    const tenant = opts.getTenant?.();
    if (tenant) headers["X-Tenant-ID"] = tenant;
    const rid = newRequestId();
    if (rid) headers["X-Request-ID"] = rid;

    const ctrl = new AbortController();
    const timeoutMs = init.timeoutMs ?? opts.timeoutMs ?? DEFAULT_TIMEOUT;
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      ctrl.abort();
    }, timeoutMs);
    const onAbort = () => ctrl.abort();
    init.signal?.addEventListener("abort", onAbort);

    let res: Response;
    try {
      res = await doFetch(url, {
        method,
        headers,
        body: init.body === undefined ? undefined : JSON.stringify(init.body),
        signal: ctrl.signal,
        cache: "no-store",
      });
    } catch (e) {
      if (init.signal?.aborted) throw e; // caller cancelled (react-query), not an error to show
      if (timedOut) {
        throw new ApiError({ kind: "timeout", message: `The request to ${path} timed out after ${Math.round(timeoutMs / 1000)}s.`, requestId: rid });
      }
      throw new ApiError({
        kind: "network",
        message: `Cannot reach the RAGOptima API at ${base || "this origin"}. Check that the backend is running and that CORS allows this origin.`,
        details: e instanceof Error ? e.message : String(e),
        requestId: rid,
      });
    } finally {
      clearTimeout(timer);
      init.signal?.removeEventListener("abort", onAbort);
    }

    let payload: unknown = null;
    const text = await res.text();
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        if (res.ok) throw new ApiError({ kind: "contract", message: `The backend returned non-JSON for ${path}.`, status: res.status });
      }
    }

    if (!res.ok) {
      const env = ErrorEnvelope.safeParse(payload);
      const rawProblems = env.success ? env.data.error.details?.["errors"] : undefined;
      const problems = Array.isArray(rawProblems) ? rawProblems.map(problemText) : [];
      const retry = Number(res.headers.get("retry-after"));
      throw new ApiError({
        kind: "http",
        status: res.status,
        code: env.success ? env.data.error.code : `http_${res.status}`,
        message: env.success ? env.data.error.message : `Request to ${path} failed with HTTP ${res.status}.`,
        problems,
        retryAfterS: Number.isFinite(retry) && retry > 0 ? retry : null,
        requestId: res.headers.get("x-request-id") ?? rid,
      });
    }

    const parsed = schema.safeParse(payload);
    if (!parsed.success) throw contractError(path, parsed.error);
    return parsed.data;
  }

  const enc = encodeURIComponent;
  const get = <S extends z.ZodType>(path: string, schema: S, query?: Query, o?: RequestOptions) => request("GET", path, schema, { query, ...o });
  const send = <S extends z.ZodType>(method: Method, path: string, schema: S, body?: unknown, o?: RequestOptions & { headers?: Record<string, string>; query?: Query }) =>
    request(method, path, schema, { body, ...o });
  const Gone = z.null();
  let studiesRoute: "/api/optimization" | "/api/studies" = "/api/optimization";

  return {
    baseUrl: base,

    // ------------------------------------------------------------------ milestone-1 surface (unchanged)
    health: (o?: RequestOptions) => request("GET", "/health", Health, o),
    capabilities: (o?: RequestOptions) => request("GET", "/api/application/capabilities", Capabilities, o),
    parameters: (o?: RequestOptions) => request("GET", "/api/configurations/parameters?limit=200", ParameterList, o),
    validateConfig: (values: ConfigValues, o?: RequestOptions & { application_id?: string | null }) => {
      const { application_id, ...rest } = o ?? {};
      return request("POST", "/api/configurations/validate", ValidateResponse, {
        body: application_id ? { values, application_id } : { values },
        ...rest,
      });
    },
    datasetStatistics: (o?: RequestOptions) => request("GET", "/api/datasets/demo/statistics", DatasetStats, o),
    runBaseline: (o?: RequestOptions) => request("POST", "/api/evaluations/baseline", Evaluation, { timeoutMs: 120_000, ...o }),
    evaluations: (q: { kind?: string; study_id?: string; limit?: number; offset?: number } = {}, o?: RequestOptions) =>
      request("GET", "/api/evaluations", EvaluationList, { query: q, ...o }),
    startOptimization: (body: StartRequest, o?: RequestOptions) =>
      request("POST", "/api/optimization/start", OptimizationResult, { body, timeoutMs: OPTIMIZATION_TIMEOUT, ...o }),
    study: (id: string, o?: RequestOptions) => request("GET", `/api/optimization/${enc(id)}`, Study, o),
    trials: (id: string, q: TrialQuery = {}, o?: RequestOptions) =>
      request("GET", `/api/optimization/${enc(id)}/trials`, TrialPage, { query: { ...q }, ...o }),
    bestTrials: (id: string, n = 5, o?: RequestOptions) =>
      request("GET", `/api/optimization/${enc(id)}/best-trials`, BestTrials, { query: { n }, ...o }),
    pareto: (id: string, o?: RequestOptions) => request("GET", `/api/optimization/${enc(id)}/pareto-frontier`, Pareto, o),
    comparison: (id: string, o?: RequestOptions) => request("GET", `/api/optimization/${enc(id)}/comparison`, Comparison, o),
    report: (id: string, o?: RequestOptions) => request("GET", `/api/reports/${enc(id)}`, Report, o),
    exportConfig: (id: string, body: ExportRequest, o?: RequestOptions) =>
      request("POST", `/api/optimization/${enc(id)}/export`, ExportResult, { body, ...o }),

    // ------------------------------------------------------------------ studies list (sibling backend)
    /**
     * The caller's studies, newest first: `GET /api/optimization` (the documented route). A backend that predates
     * it may still serve the compatibility alias `GET /api/studies`, which is tried once (and remembered) when the
     * documented route does not exist. Rejects with `isMissingEndpoint` when neither exists.
     */
    studies: async (q: PageQuery = {}, o?: RequestOptions) => {
      const query = { limit: q.limit, offset: q.offset };
      try {
        return await get(studiesRoute, StudyPage, query, o);
      } catch (first) {
        if (studiesRoute !== "/api/optimization" || !isMissingEndpoint(first)) throw first;
        try {
          const page = await get("/api/studies", StudyPage, query, o);
          studiesRoute = "/api/studies";
          return page;
        } catch (second) {
          throw isMissingEndpoint(second) ? first : second;
        }
      }
    },

    // ------------------------------------------------------------------ applications / connectors
    connectorTypes: (o?: RequestOptions) => get("/api/connectors/types", ConnectorTypes, undefined, o),
    validateConnector: (body: { type: string; spec: Record<string, unknown> }, o?: RequestOptions) => send("POST", "/api/connectors/validate", SpecValidation, body, o),
    applications: (q: PageQuery = {}, o?: RequestOptions) => get("/api/applications", ApplicationPage, { limit: q.limit ?? 100, offset: q.offset }, o),
    createApplication: (body: ApplicationCreate, o?: RequestOptions) => send("POST", "/api/applications", ApplicationRecord, body, o),
    deleteApplication: (id: string, o?: RequestOptions) => send("DELETE", `/api/applications/${enc(id)}`, Gone, undefined, o),
    testConnection: (id: string, query: string | null, o?: RequestOptions) =>
      send("POST", `/api/applications/${enc(id)}/test-connection`, ConnectionTest, query ? { query } : {}, { timeoutMs: 90_000, ...o }),
    applicationCapabilities: (id: string, live: boolean, o?: RequestOptions) =>
      get(`/api/applications/${enc(id)}/capabilities`, ApplicationCapabilities, live ? { live: true } : undefined, { timeoutMs: live ? 90_000 : undefined, ...o }),
    previewRequest: (id: string, body: { query: string; config?: ConfigValues }, o?: RequestOptions) =>
      send("POST", `/api/applications/${enc(id)}/preview-request`, RequestPreview, body, o),

    // ------------------------------------------------------------------ parameters / configurations
    /** Registry parameters with the catalog filters; always the plain array. */
    parameterList: async (q: { source?: "builtin" | "custom"; application_id?: string | null; category?: string; tunable?: boolean } = {}, o?: RequestOptions) => {
      const all = await get("/api/configurations/parameters", ParameterList, { limit: 200, ...q }, o);
      // an older backend ignores the filter and answers with every parameter: filter here too
      return q.source ? all.filter((p) => (p.source ?? "builtin") === q.source) : all;
    },
    createParameter: (body: CustomParameterCreate, o?: RequestOptions) => send("POST", "/api/configurations/parameters", Parameter, body, o),
    deleteParameter: (id: string, o?: RequestOptions) => send("DELETE", `/api/configurations/parameters/${enc(id)}`, Gone, undefined, o),
    constraints: (o?: RequestOptions) => get("/api/configurations/constraints", ConstraintList, undefined, o),
    configurations: (q: PageQuery & { application_id?: string } = {}, o?: RequestOptions) =>
      get("/api/configurations", ConfigurationPage, { limit: q.limit ?? 50, offset: q.offset, application_id: q.application_id }, o),
    createConfiguration: (body: ConfigurationCreate, o?: RequestOptions) => send("POST", "/api/configurations", ConfigurationRecord, body, o),
    deriveConfiguration: (id: string, body: { overrides: ConfigValues; name?: string; description?: string }, o?: RequestOptions) =>
      send("POST", `/api/configurations/${enc(id)}/versions`, ConfigurationRecord, body, o),
    configurationHistory: (id: string, o?: RequestOptions) => get(`/api/configurations/${enc(id)}/history`, ConfigurationHistory, undefined, o),
    configurationDiff: (a: string, b: string, o?: RequestOptions) => get(`/api/configurations/${enc(a)}/diff/${enc(b)}`, ConfigurationDiff, undefined, o),

    // ------------------------------------------------------------------ search spaces
    searchSpaces: (q: PageQuery = {}, o?: RequestOptions) => get("/api/search-spaces", SearchSpacePage, { limit: q.limit ?? 100, offset: q.offset }, o),
    searchSpace: (id: string, o?: RequestOptions) => get(`/api/search-spaces/${enc(id)}`, SearchSpaceRecord, undefined, o),
    searchSpaceVersions: (id: string, o?: RequestOptions) => get(`/api/search-spaces/${enc(id)}/versions`, SearchSpaceVersions, undefined, o),
    createSearchSpace: (body: SearchSpaceCreate, o?: RequestOptions) => send("POST", "/api/search-spaces", SearchSpaceRecord, body, o),
    deleteSearchSpace: (id: string, o?: RequestOptions) => send("DELETE", `/api/search-spaces/${enc(id)}`, Gone, undefined, o),
    validateSearchSpace: (body: { definition: SearchSpaceCreate["definition"]; application_id?: string | null }, o?: RequestOptions) =>
      send("POST", "/api/search-spaces/validate", SearchSpaceAnalysis, body, o),

    // ------------------------------------------------------------------ datasets
    datasets: (q: PageQuery = {}, o?: RequestOptions) => get("/api/datasets", DatasetPage, { limit: q.limit ?? 100, offset: q.offset }, o),
    dataset: (id: string, o?: RequestOptions) => get(`/api/datasets/${enc(id)}`, DatasetRecord, undefined, o),
    importDataset: (body: DatasetImport, o?: RequestOptions) => send("POST", "/api/datasets/import", DatasetImportResult, body, { timeoutMs: 120_000, ...o }),
    createDataset: (body: DatasetCreate, o?: RequestOptions) => send("POST", "/api/datasets", DatasetImportResult, body, { timeoutMs: 120_000, ...o }),
    deleteDataset: (id: string, o?: RequestOptions) => send("DELETE", `/api/datasets/${enc(id)}`, Gone, undefined, o),
    datasetStats: (id: string, o?: RequestOptions, version?: number) => get(`/api/datasets/${enc(id)}/statistics`, DatasetStats, version === undefined ? undefined : { version }, o),
    datasetQuality: (id: string, o?: RequestOptions) => get(`/api/datasets/${enc(id)}/quality`, DatasetQuality, undefined, { timeoutMs: 60_000, ...o }),
    datasetVersions: (id: string, o?: RequestOptions) => get(`/api/datasets/${enc(id)}/versions`, DatasetVersions, undefined, o),
    /** Holdout cases are never requested: the backend hides them unless `reveal_holdout` + a reason are sent. */
    datasetCases: (id: string, q: PageQuery & { partition?: "train" | "validation"; q?: string } = {}, o?: RequestOptions) =>
      get(`/api/datasets/${enc(id)}/cases`, DatasetCasePage, { limit: q.limit ?? 20, offset: q.offset, partition: q.partition, q: q.q }, o),

    // ------------------------------------------------------------------ background jobs
    /** `Idempotency-Key` makes a retried submit return the original job (`created: false`) instead of a duplicate. */
    submitJob: (body: JobRequest, idempotencyKey: string, o?: RequestOptions) =>
      send("POST", "/api/jobs/optimization", Job, body, { headers: { "Idempotency-Key": idempotencyKey }, ...o }),
    jobs: (q: PageQuery & { status?: string } = {}, o?: RequestOptions) => get("/api/jobs", JobPage, { limit: q.limit ?? 20, offset: q.offset, status: q.status }, o),
    job: (id: string, o?: RequestOptions) => get(`/api/jobs/${enc(id)}`, Job, undefined, o),
    pauseJob: (id: string, o?: RequestOptions) => send("POST", `/api/jobs/${enc(id)}/pause`, Job, undefined, o),
    resumeJob: (id: string, o?: RequestOptions) => send("POST", `/api/jobs/${enc(id)}/resume`, Job, undefined, o),
    cancelJob: (id: string, o?: RequestOptions) => send("POST", `/api/jobs/${enc(id)}/cancel`, Job, undefined, o),

    // ------------------------------------------------------------------ analytics (train-partition trials only)
    parameterImportance: (id: string, q: AnalysisQuery = {}, o?: RequestOptions) =>
      get(`/api/optimization/${enc(id)}/parameter-importance`, ImportanceAnalysis, { ...q }, { timeoutMs: ANALYSIS_TIMEOUT, ...o }),
    sensitivity: (id: string, q: AnalysisQuery = {}, o?: RequestOptions) =>
      get(`/api/optimization/${enc(id)}/sensitivity`, SensitivityAnalysis, { ...q }, { timeoutMs: ANALYSIS_TIMEOUT, ...o }),
    recommendations: (id: string, q: AnalysisQuery = {}, o?: RequestOptions) =>
      get(`/api/optimization/${enc(id)}/recommendations`, RecommendationsAnalysis, { ...q }, { timeoutMs: ANALYSIS_TIMEOUT, ...o }),
    createComparison: (body: CompareRequest, o?: RequestOptions) => send("POST", "/api/comparisons", PairedComparison, body, { timeoutMs: ANALYSIS_TIMEOUT, ...o }),
    comparisons: (q: PageQuery & { study_id?: string } = {}, o?: RequestOptions) =>
      get("/api/comparisons", ComparisonList, { limit: q.limit ?? 20, offset: q.offset, study_id: q.study_id }, o),
    comparisonById: (id: string, o?: RequestOptions) => get(`/api/comparisons/${enc(id)}`, PairedComparison, undefined, o),
    generateReportAnalytics: (id: string, o?: RequestOptions) =>
      send("POST", `/api/reports/${enc(id)}/analytics`, ReportAnalytics, undefined, { timeoutMs: ANALYSIS_TIMEOUT, ...o }),
    reportAnalytics: (id: string, o?: RequestOptions) => get(`/api/reports/${enc(id)}/analytics`, ReportAnalytics, undefined, o),
  };
}

/** Fetch every trial of a study by paging (backend page limit is 500). */
export async function fetchAllTrials(client: ApiClient, studyId: string, o?: RequestOptions) {
  const pageSize = 500;
  const first = await client.trials(studyId, { limit: pageSize, offset: 0, sort: "number", order: "asc" }, o);
  const items = [...first.items];
  while (items.length < first.total) {
    const next = await client.trials(studyId, { limit: pageSize, offset: items.length, sort: "number", order: "asc" }, o);
    if (next.items.length === 0) break;
    items.push(...next.items);
  }
  return items;
}
