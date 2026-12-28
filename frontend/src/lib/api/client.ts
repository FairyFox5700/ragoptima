import type { z } from "zod";
import { ApiError, contractError } from "./errors";
import type {
  ExportRequest,
  StartRequest} from "./schemas";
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
  ParameterList,
  Pareto,
  Report,
  Study,
  TrialPage,
  ValidateResponse,
  type ConfigValues,
} from "./schemas";

export interface ApiClientOptions {
  baseUrl: string;
  /** Optional X-API-Key (backend `--api-key`). Read lazily so the user can change it at runtime. */
  getApiKey?: () => string | null;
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

const DEFAULT_TIMEOUT = 30_000;
/** POST /api/optimization/start is synchronous (up to 200 trials); give it a generous ceiling. */
export const OPTIMIZATION_TIMEOUT = 30 * 60_000;

export type ApiClient = ReturnType<typeof createApiClient>;

export function createApiClient(opts: ApiClientOptions) {
  const base = opts.baseUrl.replace(/\/+$/, "");
  const doFetch: typeof fetch = (...args) => (opts.fetchImpl ?? globalThis.fetch)(...args);

  async function request<S extends z.ZodType>(
    method: "GET" | "POST",
    path: string,
    schema: S,
    init: { body?: unknown; query?: Record<string, string | number | undefined> } & RequestOptions = {},
  ): Promise<z.infer<S>> {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(init.query ?? {})) if (v !== undefined) qs.set(k, String(v));
    const url = `${base}${path}${qs.size > 0 ? `?${qs.toString()}` : ""}`;
    const headers: Record<string, string> = { Accept: "application/json" };
    if (init.body !== undefined) headers["Content-Type"] = "application/json";
    const key = opts.getApiKey?.();
    if (key) headers["X-API-Key"] = key;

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
        throw new ApiError({ kind: "timeout", message: `The request to ${path} timed out after ${Math.round(timeoutMs / 1000)}s.` });
      }
      throw new ApiError({
        kind: "network",
        message: `Cannot reach the RAGOptima API at ${base || "this origin"}. Check that the backend is running and that CORS allows this origin.`,
        details: e instanceof Error ? e.message : String(e),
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
      throw new ApiError({
        kind: "http",
        status: res.status,
        code: env.success ? env.data.error.code : `http_${res.status}`,
        message: env.success ? env.data.error.message : `Request to ${path} failed with HTTP ${res.status}.`,
      });
    }

    const parsed = schema.safeParse(payload);
    if (!parsed.success) throw contractError(path, parsed.error);
    return parsed.data;
  }

  const enc = encodeURIComponent;

  return {
    baseUrl: base,
    health: (o?: RequestOptions) => request("GET", "/health", Health, o),
    capabilities: (o?: RequestOptions) => request("GET", "/api/application/capabilities", Capabilities, o),
    parameters: (o?: RequestOptions) => request("GET", "/api/configurations/parameters?limit=200", ParameterList, o),
    validateConfig: (values: ConfigValues, o?: RequestOptions) =>
      request("POST", "/api/configurations/validate", ValidateResponse, { body: { values }, ...o }),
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
