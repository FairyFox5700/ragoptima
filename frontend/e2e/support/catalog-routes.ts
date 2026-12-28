import { load, STUDY_ID } from "./fixtures-load";

export interface Ctx {
  method: string;
  path: string;
  url: URL;
  body: any;
  headers: Record<string, string>;
  json: (body: unknown, status?: number, headers?: Record<string, string>) => Promise<void>;
  err: (status: number, code: string, message: string, headers?: Record<string, string>) => Promise<void>;
}

export interface CatalogOptions {
  /** behave like a backend that predates the catalog/platform/analytics APIs: bare FastAPI 404s */
  legacy?: boolean;
  /** mutating requests whose path matches answer 403 (role lacks permission) */
  forbid?: RegExp;
  /** requests whose path matches answer 429 with Retry-After */
  rateLimit?: RegExp;
  /** neither GET /api/optimization nor the /api/studies alias exists (a backend that predates the studies list) */
  noStudiesList?: boolean;
  /** only the compatibility alias GET /api/studies exists; the documented GET /api/optimization answers 404 */
  studiesAliasOnly?: boolean;
}

const NEW_PATHS = [
  /^\/api\/applications/,
  /^\/api\/connectors/,
  /^\/api\/search-spaces/,
  /^\/api\/jobs/,
  /^\/api\/comparisons/,
  /^\/api\/configurations(?!\/(parameters|validate))(\/|$)/,
  /^\/api\/configurations\/parameters\/[^/]+$/,
  /^\/api\/datasets(?!\/demo\/statistics$)/,
  /^\/api\/optimization\/[^/]+\/(parameter-importance|sensitivity|recommendations)$/,
  /^\/api\/reports\/[^/]+\/analytics$/,
  /^\/api\/optimization$/,
  /^\/api\/studies$/,
];

export const isNewPath = (path: string) => NEW_PATHS.some((re) => re.test(path));

const clone = <T,>(v: T): T => structuredClone(v);
const page = (all: any[], url: URL, extra: Record<string, unknown> = {}) => {
  const limit = Number(url.searchParams.get("limit") ?? 50);
  const offset = Number(url.searchParams.get("offset") ?? 0);
  return { total: all.length, limit, offset, sort: "created_at", order: "desc", items: all.slice(offset, offset + limit), ...extra };
};

/** Stateful, contract-faithful stand-in for the catalog, platform and analytics endpoints (recorded payloads). */
export function createCatalogMock(opts: CatalogOptions) {
  const st = {
    apps: clone(load<any>("target-applications").items) as any[],
    params: clone(load<any>("parameters-custom").items) as any[],
    configs: clone(load<any>("configurations-list").items) as any[],
    spaces: clone(load<any>("target-search-spaces").items) as any[],
    datasets: clone(load<any>("target-datasets").items) as any[],
    jobs: new Map<string, any>(),
    comparisons: clone(load<any>("comparisons-list").items) as any[],
    analyticsReport: null as any,
    n: 0,
  };
  for (const j of [load<any>("job-succeeded"), load<any>("job-paused"), load<any>("job-cancelled")]) st.jobs.set(j.id, clone(j));
  const next = (p: string) => `${p}-${++st.n}`;

  const TG_DATASET = load<any>("target-datasets").items.find((d: any) => !d.builtin)?.id;
  const TG_SPACE = load<any>("target-search-spaces").items.find((s: any) => s.name === "topk-for-contracts")?.id;
  const synth = (rec: any, extra: Record<string, unknown> = {}) => ({ total: rec.current_version ?? 1, items: Array.from({ length: rec.current_version ?? 1 }, (_, i) => ({ version: i + 1, content_hash: rec.content_hash ?? "0".repeat(64), note: "", created_at: rec.created_at, ...extra })) });
  /** recorded two-version histories for the seeded records; one synthesized version for anything created in a test */
  const versionsOfDataset = (d: any): any => (d.id === TG_DATASET ? load("target-dataset-versions") : synth(d, { source: "api" }));
  const versionsOfSpace = (s: any): any => (s.id === TG_SPACE ? load("target-search-space-versions") : synth(s));

  /** The backend's refusals of a study/job request that names registered targets (recorded wording). */
  const targetError = (body: any): { status: number; code: string; message: string } | null => {
    const ids = ["application_id", "dataset_id", "dataset_version", "search_space_id", "search_space_version"].filter((k) => body?.[k] !== undefined && body?.[k] !== null);
    if (ids.length === 0) return null;
    if (opts.legacy) return { status: 422, code: "invalid_request", message: `Extra inputs are not permitted: ${ids.join(", ")}` };
    const app = body.application_id, ds = body.dataset_id, sp = body.search_space_id;
    if (body.dataset_version != null && !ds) return { status: 400, code: "invalid_request", message: "1 validation error for TargetSelection\n  Value error, dataset_version needs dataset_id" };
    if (body.search_space_version != null && !sp) return { status: 400, code: "invalid_request", message: "1 validation error for TargetSelection\n  Value error, search_space_version needs search_space_id" };
    if (sp && body.search_space !== undefined && body.search_space !== "demo") return { status: 400, code: "invalid_request", message: "give either an inline search_space or search_space_id, not both" };
    if (app && !st.apps.some((a) => a.id === app)) return { status: 404, code: "not_found", message: `application '${app}' not found` };
    const dataset = ds ? st.datasets.find((d) => d.id === ds) : null;
    if (ds && !dataset) return { status: 404, code: "not_found", message: `dataset '${ds}' not found` };
    if (dataset && body.dataset_version != null && !versionsOfDataset(dataset).items.some((v: any) => v.version === body.dataset_version)) return { status: 404, code: "not_found", message: `dataset '${ds}' version ${body.dataset_version} not found` };
    const space = sp ? st.spaces.find((s) => s.id === sp) : null;
    if (sp && !space) return { status: 404, code: "not_found", message: `search space '${sp}' not found` };
    if (space && body.search_space_version != null && !versionsOfSpace(space).items.some((v: any) => v.version === body.search_space_version)) return { status: 404, code: "not_found", message: `search space '${sp}' version ${body.search_space_version} not found` };
    if (space && space.application_id && space.application_id !== (app || "demo")) {
      return { status: 422, code: "search_space_application_mismatch", message: `search space '${sp}' belongs to application '${space.application_id}', not '${app || "demo"}'; use a search space for this application` };
    }
    if (app && !sp && (body.search_space === undefined || body.search_space === "demo")) {
      const e = load<any>("target-err-demo-space-unsupported").error; // recorded: the demo space names parameters the app does not map
      return { status: 400, code: e.code, message: e.message };
    }
    return null;
  };

  return {
    state: st,
    targetError,
    async handle(c: Ctx): Promise<boolean> {
      const { method, path, url } = c;
      const paramsCollection = path === "/api/configurations/parameters" && (method === "POST" || (url.searchParams.get("source") === "custom" && !opts.legacy));
      if (!isNewPath(path) && !paramsCollection) return false;
      if (opts.legacy) {
        await c.err(404, "not_found", "Not Found");
        return true;
      }
      if (opts.rateLimit?.test(path)) {
        await c.err(429, "rate_limited", "too many requests", { "retry-after": "3", "access-control-expose-headers": "retry-after, x-request-id" });
        return true;
      }
      if (method !== "GET" && opts.forbid?.test(path)) {
        await c.err(403, "forbidden", "role 'viewer' lacks permission 'run'");
        return true;
      }
      const m = (re: RegExp) => path.match(re);
      const GET = method === "GET", POST = method === "POST", DEL = method === "DELETE";

      // ---- studies list: the documented GET /api/optimization, or the compatibility alias GET /api/studies
      if (path === "/api/studies" || path === "/api/optimization") {
        if (opts.noStudiesList || (opts.studiesAliasOnly && path === "/api/optimization")) {
          await c.err(404, "not_found", "Not Found");
          return true;
        }
        await c.json(page(load<any>("studies-list").items, url, { total: load<any>("studies-list").total }));
        return true;
      }
      // ---- connectors / applications
      if (path === "/api/connectors/types") return void (await c.json(load("connector-types"))), true;
      if (path === "/api/connectors/validate") {
        const spec = c.body?.spec ?? {};
        if (spec.base_url === "not-a-url") return void (await c.json({ ...load<any>("connector-validate-ok"), valid: false, errors: ["base_url: must be an http(s) URL"] })), true;
        return void (await c.json(load("connector-validate-ok"))), true;
      }
      if (path === "/api/applications") {
        if (POST) {
          const a = { ...clone(load<any>("application-created")), id: next("app"), name: c.body.name, description: c.body.description ?? "", type: c.body.type };
          st.apps.push(a);
          return void (await c.json(a, 201)), true;
        }
        return void (await c.json(page(st.apps, url, { total: st.apps.length }))), true;
      }
      let am = m(/^\/api\/applications\/([^/]+)$/);
      if (am && DEL) {
        const i = st.apps.findIndex((a) => a.id === am![1]);
        if (i < 0 || st.apps[i].builtin) return void (await c.err(i < 0 ? 404 : 409, i < 0 ? "not_found" : "conflict", i < 0 ? "application not found" : "the built-in application cannot be deleted")), true;
        st.apps.splice(i, 1);
        return void (await c.json(null, 204)), true;
      }
      am = m(/^\/api\/applications\/([^/]+)\/(test-connection|capabilities|preview-request)$/);
      if (am) {
        const demo = am[1] === "demo";
        if (am[2] === "test-connection") return void (await c.json(load(demo ? "application-demo-test-connection" : "application-test-connection"))), true;
        if (am[2] === "capabilities") {
          if (demo || url.searchParams.get("live") === "true") return void (await c.json(load(demo ? "application-demo-capabilities" : "application-capabilities-live"))), true;
          return void (await c.json({ ...clone(load<any>("target-application-capabilities")), application_id: am[1] })), true;
        }
        return void (await c.json(load("application-preview-request"))), true;
      }
      // ---- parameters / configurations
      if (path === "/api/configurations/parameters" && (POST || url.searchParams.get("source") === "custom")) {
        if (POST) {
          const p = { ...clone(load<any>("parameter-created")), ...c.body, source: "custom" };
          if (st.params.some((x) => x.id === p.id)) return void (await c.err(409, "conflict", `parameter '${p.id}' already exists`)), true;
          st.params.push(p);
          return void (await c.json(p, 201)), true;
        }
        return void (await c.json(page(st.params, url, { total: st.params.length }))), true;
      }
      const pm = m(/^\/api\/configurations\/parameters\/([^/]+)$/);
      if (pm && DEL) {
        st.params = st.params.filter((p) => p.id !== pm[1]);
        return void (await c.json(null, 204)), true;
      }
      if (path === "/api/configurations/constraints") return void (await c.json(load("constraints"))), true;
      if (path === "/api/configurations") {
        if (POST) {
          const r = { ...clone(load<any>("configuration-created")), config_id: next("cfg"), name: c.body.name, description: c.body.description ?? "", tags: c.body.tags ?? [], values: c.body.values, version: 1 };
          st.configs.unshift(r);
          return void (await c.json(r, 201)), true;
        }
        return void (await c.json(page(st.configs, url, { total: st.configs.length }))), true;
      }
      let cm = m(/^\/api\/configurations\/([^/]+)\/versions$/);
      if (cm && POST) {
        const base = st.configs.find((x) => x.config_id === cm![1]);
        if (!base) return void (await c.err(404, "not_found", "configuration not found")), true;
        const r = { ...clone(load<any>("configuration-derived")), config_id: next("cfg"), name: c.body.name ?? base.name, version: base.version + 1, values: { ...base.values, ...c.body.overrides } };
        st.configs.unshift(r);
        return void (await c.json(r, 201)), true;
      }
      cm = m(/^\/api\/configurations\/([^/]+)\/history$/);
      if (cm && GET) {
        const base = st.configs.find((x) => x.config_id === cm![1]);
        const items = base ? st.configs.filter((x) => x.name === base.name) : [];
        return void (await c.json({ total: items.length, items })), true;
      }
      cm = m(/^\/api\/configurations\/([^/]+)\/diff\/([^/]+)$/);
      if (cm && GET) return void (await c.json({ ...load<any>("configuration-diff"), from: cm[1], to: cm[2] })), true;
      // ---- search spaces
      if (path === "/api/search-spaces/validate") {
        const bad = Object.keys(c.body?.definition?.parameters ?? {}).length === 0 && !c.body?.definition?.parameters?.length;
        return void (await c.json(load(bad ? "search-space-validate-bad" : "search-space-validate"))), true;
      }
      if (path === "/api/search-spaces") {
        if (POST) {
          const s = { ...clone(load<any>("search-space-created")), id: next("space"), name: c.body.name, definition: c.body.definition, description: c.body.description ?? "" };
          st.spaces.unshift(s);
          return void (await c.json(s, 201)), true;
        }
        return void (await c.json(page(st.spaces, url, { total: st.spaces.length }))), true;
      }
      const sm = m(/^\/api\/search-spaces\/([^/]+)(\/versions)?$/);
      if (sm) {
        if (DEL) {
          st.spaces = st.spaces.filter((s) => s.id !== sm[1]);
          return void (await c.json(null, 204)), true;
        }
        const s = st.spaces.find((x) => x.id === sm[1]);
        if (!s) return void (await c.err(404, "not_found", "search space not found")), true;
        return void (await c.json(sm[2] ? versionsOfSpace(s) : s)), true;
      }
      // ---- datasets
      if (path === "/api/datasets" || path === "/api/datasets/import") {
        if (POST) {
          if (c.body?.name === "bad-rows") {
            return void (await c.json({ error: { code: "invalid_dataset", message: "1 row is invalid", details: { errors: [{ row: 3, field: "ground_truth", message: "required" }] } } }, 422)), true;
          }
          const d = { ...clone(load<any>("dataset-import")), id: next("ds"), name: c.body.name, description: c.body.description ?? "", tags: c.body.tags ?? [] };
          st.datasets.unshift(d);
          return void (await c.json(d, 201)), true;
        }
        return void (await c.json(page(st.datasets, url, { total: st.datasets.length }))), true;
      }
      const dm = m(/^\/api\/datasets\/([^/]+)(?:\/(statistics|quality|versions|cases))?$/);
      if (dm) {
        const [, id, sub] = dm;
        if (DEL) {
          st.datasets = st.datasets.filter((d) => d.id !== id);
          return void (await c.json(null, 204)), true;
        }
        const d = st.datasets.find((x) => x.id === id);
        if (!d) return void (await c.err(404, "not_found", "dataset not found")), true;
        if (!sub) return void (await c.json(d)), true;
        if (sub === "statistics") {
          const stats = clone(load<any>(id === "demo" ? "dataset-demo-statistics" : "dataset-statistics"));
          const v = url.searchParams.get("version");
          if (v) stats.version = Number(v);
          return void (await c.json(stats)), true;
        }
        if (sub === "quality") return void (await c.json(load("dataset-quality"))), true;
        if (sub === "versions") return void (await c.json(versionsOfDataset(d))), true;
        return void (await c.json(load("dataset-cases"))), true;
      }
      // ---- jobs
      if (path === "/api/jobs/optimization" && POST) {
        const refused = targetError(c.body);
        if (refused) return void (await c.err(refused.status, refused.code, refused.message)), true;
        const j = { ...clone(load<any>("job-queued")), id: next("job"), study_id: null, status: "queued", display_status: "queued" };
        st.jobs.set(j.id, j);
        return void (await c.json(j, 202)), true;
      }
      if (path === "/api/jobs") {
        const status = url.searchParams.get("status");
        const all = [...st.jobs.values()].reverse().filter((j) => !status || j.status === status);
        return void (await c.json(page(all, url, { total: all.length }))), true;
      }
      const jm = m(/^\/api\/jobs\/([^/]+)(?:\/(pause|resume|cancel))?$/);
      if (jm) {
        const j = st.jobs.get(jm[1]!);
        if (!j) return void (await c.err(404, "not_found", `job '${jm[1]}' not found`)), true;
        const act = jm[2];
        if (!act) return void (await c.json(j)), true;
        const ok = (act === "pause" && ["queued", "running"].includes(j.status)) || (act === "resume" && j.status === "paused") || (act === "cancel" && !["succeeded", "failed", "cancelled"].includes(j.status));
        if (!ok) return void (await c.err(409, "invalid_transition", `cannot ${act} a ${j.status} job`)), true;
        const to = act === "pause" ? "paused" : act === "resume" ? "running" : "cancelled";
        j.status = to;
        j.display_status = to;
        if (to === "running") j.study_id = STUDY_ID;
        return void (await c.json(j)), true;
      }
      // ---- analytics
      const an = m(/^\/api\/optimization\/([^/]+)\/(parameter-importance|sensitivity|recommendations)$/);
      if (an) {
        const name = an[2] === "parameter-importance" ? "an-importance" : an[2] === "sensitivity" ? "an-sensitivity" : "an-recommendations";
        return void (await c.json(load(name))), true;
      }
      if (path === "/api/comparisons" && POST) {
        const r = { ...clone(load<any>("comparison-created")), comparison_id: next("cmp") };
        st.comparisons.unshift({ comparison_id: r.comparison_id, study_id: r.study_id, created_at: r.created_at, summary: r.summary });
        return void (await c.json(r, 201)), true;
      }
      if (path === "/api/comparisons") return void (await c.json(page(st.comparisons, url, { total: st.comparisons.length }))), true;
      if (m(/^\/api\/comparisons\/[^/]+$/)) return void (await c.json(load("comparison-created"))), true;
      const ra = m(/^\/api\/reports\/([^/]+)\/analytics$/);
      if (ra) {
        if (POST) {
          st.analyticsReport = load("an-report");
          return void (await c.json(st.analyticsReport, 201)), true;
        }
        if (!st.analyticsReport) return void (await c.err(404, "not_found", "no analytics report for this study")), true;
        return void (await c.json(st.analyticsReport)), true;
      }
      return false;
    },
  };
}
