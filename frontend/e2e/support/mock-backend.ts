import type { Page, Route } from "@playwright/test";
import { createCatalogMock, type CatalogOptions } from "./catalog-routes";
import { load, NSGA_ID, STUDY_ID } from "./fixtures-load";

export { load, NSGA_ID, STUDY_ID };
export const MOCK_API = "http://mock-backend.test:8000";

export interface MockOptions extends CatalogOptions {
  /** every request fails at the network layer */
  down?: boolean;
  /** respond 401 until a request carries this X-API-Key */
  requireKey?: string;
  /** study ids that exist (others 404); defaults to the two recorded studies */
  failComparison404?: boolean;
}

export interface MockHandle {
  /** all API requests seen, in order */
  requests: { method: string; path: string; search: string; body: unknown; headers: Record<string, string> }[];
  setDown(v: boolean): void;
  /** resolve the held POST /api/optimization/start (live-run scenario) */
  releaseStart(): void;
  count(method: string, pathRe: RegExp): number;
  /** the stateful catalog/platform mock (applications, configurations, datasets, jobs …) */
  catalog?: ReturnType<typeof createCatalogMock>["state"];
}

const json = (route: Route, body: unknown, status = 200, headers: Record<string, string> = {}) =>
  status === 204 ? route.fulfill({ status, headers }) : route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body), headers });
const err = (route: Route, status: number, code: string, message: string, headers: Record<string, string> = {}) => json(route, { error: { code, message } }, status, headers);

/**
 * Network-level mock of the backend (isolated frontend tests only). Payloads are the recorded real
 * responses, so the UI is exercised against the true contract.
 */
export async function installMockBackend(page: Page, opts: MockOptions = {}): Promise<MockHandle> {
  const handle: MockHandle = {
    requests: [],
    setDown: (v) => (state.down = v),
    releaseStart: () => state.release?.(),
    count: (m, re) => handle.requests.filter((r) => r.method === m && re.test(r.path)).length,
  };
  const state: { down: boolean; release?: () => void; started: boolean; released: boolean; trialPolls: number } = { down: !!opts.down, started: false, released: false, trialPolls: 0 };

  const studies: Record<string, { study: any; trials: any; report: any; pareto: any }> = {
    [STUDY_ID]: { study: load("study"), trials: load("trials"), report: load("report"), pareto: load("pareto") },
    [NSGA_ID]: { study: load("study-nsga2"), trials: load("trials-nsga2"), report: load("report-nsga2"), pareto: load("pareto-nsga2") },
  };
  const LIVE_ID = "live-study-0001";
  const baseEval = load<any>("baseline-run");
  const evalList = load<any>("evaluations");
  const catalog = createCatalogMock(opts);
  handle.catalog = catalog.state;

  await page.route(`${MOCK_API}/**`, async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    let body: unknown = null;
    try {
      body = req.postDataJSON();
    } catch {
      body = null;
    }
    handle.requests.push({ method: req.method(), path, search: url.search, body, headers: req.headers() });

    if (req.method() === "OPTIONS") {
      return route.fulfill({ status: 204, headers: { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "*" } });
    }
    if (state.down) return route.abort("connectionrefused");
    if (opts.requireKey && path !== "/health" && req.headers()["x-api-key"] !== opts.requireKey) return err(route, 401, "unauthorized", "missing or invalid X-API-Key");

    const m = (re: RegExp) => path.match(re);
    if (
      await catalog.handle({
        method: req.method(),
        path,
        url,
        body,
        headers: req.headers(),
        json: async (b, s, h) => void (await json(route, b, s, h)),
        err: async (s, c, msg, h) => void (await err(route, s, c, msg, h)),
      })
    )
      return;
    if (path === "/health") return json(route, load("health"));
    if (path === "/api/application/capabilities") return json(route, load("capabilities"));
    if (path === "/api/configurations/parameters") return json(route, load("parameters"));
    if (path === "/api/configurations/validate") {
      const values = (body as { values: Record<string, number> }).values;
      return json(route, values.chunk_size !== undefined && values.chunk_size < 200 ? load("validate-bad") : load("validate-ok"));
    }
    if (path === "/api/datasets/demo/statistics") return json(route, load("dataset-stats"));
    if (path === "/api/evaluations/baseline" && req.method() === "POST") return json(route, baseEval);
    if (path === "/api/evaluations" && url.searchParams.get("study_id") === STUDY_ID) return json(route, load("evaluations-study"));
    if (path === "/api/evaluations") {
      const items = state.started ? [...evalList.items, { ...baseEval, id: "live-base", kind: "baseline", study_id: LIVE_ID }] : evalList.items;
      const kind = url.searchParams.get("kind");
      const limit = Number(url.searchParams.get("limit") ?? 50);
      const filtered = kind ? items.filter((e: any) => e.kind === kind) : items;
      return json(route, { total: filtered.length, items: limit === 1 ? filtered.slice(0, 1) : filtered });
    }
    if (path === "/api/optimization/start") {
      const refused = catalog.targetError(body);
      if (refused) return err(route, refused.status, refused.code, refused.message);
      state.started = true;
      await new Promise<void>((res) => {
        state.release = () => {
          state.released = true;
          res();
        };
      });
      const start = load<any>("start");
      return json(route, { ...start, study_id: LIVE_ID });
    }
    const sm = m(/^\/api\/optimization\/([^/]+)(?:\/(trials|best-trials|pareto-frontier|comparison|export))?$/);
    if (sm) {
      const [, id, sub] = sm;
      const isLive = id === LIVE_ID;
      const s = isLive ? { study: { ...load<any>("study"), id: LIVE_ID, name: "live-run" }, trials: load<any>("trials"), report: null, pareto: null } : studies[id!];
      if (!s) return err(route, 404, "not_found", `study '${id}' not found`);
      if (isLive) {
        const total = state.released ? 6 : Math.min(2 + state.trialPolls, 5);
        if (sub === "trials") state.trialPolls++;
        if (!sub) return json(route, state.released ? s.study : { ...s.study, status: "running", n_trials: total, summary: null, stop_reason: null });
        if (sub === "trials") return json(route, { total, limit: 500, offset: 0, items: s.trials.items.slice(0, total).map((t: any) => ({ ...t, study_id: LIVE_ID })) });
      }
      if (!sub) return json(route, s.study);
      if (sub === "trials") {
        const st = url.searchParams.get("state");
        const sort = url.searchParams.get("sort") ?? "number";
        const order = url.searchParams.get("order") ?? "asc";
        const items = [...s.trials.items].filter((t: any) => !st || t.state === st);
        items.sort((a: any, b: any) => ((a[sort] ?? 0) - (b[sort] ?? 0)) * (order === "desc" ? -1 : 1));
        const limit = Number(url.searchParams.get("limit") ?? 50), offset = Number(url.searchParams.get("offset") ?? 0);
        return json(route, { total: items.length, limit, offset, items: items.slice(offset, offset + limit) });
      }
      if (sub === "best-trials") return json(route, { items: [...s.trials.items].sort((a: any, b: any) => b.score - a.score).slice(0, Number(url.searchParams.get("n") ?? 5)), ranked_by: "weighted normalized score (feasible trials only)" });
      if (sub === "pareto-frontier") return json(route, s.pareto);
      if (sub === "comparison") {
        if (opts.failComparison404) return err(route, 404, "not_found", "no holdout comparison exists for this study");
        const sum = s.study.summary;
        return json(route, { partition: "holdout", config_diff: sum.config_diff, metrics: sum.comparison, regressions: sum.regressions, n_cases: sum.n_holdout_cases, simulated: true });
      }
      if (sub === "export") {
        const b = body as { approved_by: string; format: string };
        if (!b.approved_by?.trim()) return err(route, 403, "export_refused", "explicit human approval (approved_by) is required for export");
        return json(route, { ...load<any>("export"), format: b.format, approved_by: b.approved_by });
      }
    }
    const rm = m(/^\/api\/reports\/([^/]+)$/);
    if (rm) {
      const s = studies[rm[1]!];
      return s ? json(route, s.report) : err(route, 404, "not_found", `study '${rm[1]}' not found`);
    }
    return err(route, 404, "not_found", `unmocked ${req.method()} ${path}`);
  });

  return handle;
}
