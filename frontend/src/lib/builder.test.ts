import { describe, expect, it } from "vitest";
import { fx } from "@/test/fixtures";
import { JobRequest, ParameterList, StartRequest } from "@/lib/api/schemas";
import { buildJobRequest, buildStartRequest, emptyTarget, formFromSearchSpace, initialForm, type BuilderForm, type TargetForm } from "./builder";

const params = ParameterList.parse(fx.parameters);
const supported = fx.capabilities.supported_parameters;
const build = (f: Partial<BuilderForm>) => buildStartRequest({ ...initialForm, ...f }, params, supported);

describe("buildStartRequest", () => {
  it("default form → preset request with the demo search space", () => {
    const r = build({});
    expect(r.ok).toBe(true);
    if (r.ok) expect(r.request).toMatchObject({ algorithm: "tpe", mode: "quality_first", search_space: "demo", max_trials: 30, seed: 0, top_n_for_validation: 3, objectives: null });
  });
  it("reports field errors for bad numbers and limits", () => {
    const r = build({ maxTrials: "500", seed: "x", topN: "11", maxSeconds: "99999", maxCost: "-1", patience: "0" });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(Object.keys(r.errors).sort()).toEqual(["max_cost", "max_seconds", "max_trials", "patience", "seed", "top_n"]);
  });
  it("needs a hard budget", () => {
    const r = build({ maxTrials: "" });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.errors.max_trials).toMatch(/hard budget/);
  });
  it("custom objectives are validated and sent", () => {
    const bad = build({ mode: "custom", objectives: [{ metric: "mrr", direction: "maximize", lower: "1", upper: "0", weight: "0" }] });
    expect(bad.ok).toBe(false);
    if (!bad.ok) expect(bad.errors).toMatchObject({ "objectives.0.upper": expect.any(String), "objectives.0.weight": expect.any(String) });
    const good = build({ mode: "custom", objectives: [{ metric: "mrr", direction: "maximize", lower: "0", upper: "1", weight: "2" }], constraints: [{ metric: "faithfulness", op: ">=", threshold: "0.9" }] });
    expect(good.ok).toBe(true);
    if (good.ok) {
      expect(good.request.mode).toBeNull();
      expect(good.request.objectives?.objectives[0]).toEqual({ metric: "mrr", direction: "maximize", lower: 0, upper: 1, weight: 2 });
      expect(good.request.objectives?.constraints).toEqual([{ metric: "faithfulness", op: ">=", threshold: 0.9 }]);
    }
  });
  it("NSGA-II requires two objectives", () => {
    const one = build({ algorithm: "nsga2", mode: "custom", objectives: [{ metric: "mrr", direction: "maximize", lower: "0", upper: "1", weight: "1" }] });
    expect(one.ok).toBe(false);
  });
  it("custom search space: ranges, choices, coercion and registry bounds", () => {
    const sel = (o: object) => ({ enabled: true, min: "", max: "", choices: [] as string[], ...o });
    const ok = build({
      searchSpace: "custom",
      params: {
        top_k: sel({ min: "2", max: "8" }),
        retrieval_strategy: sel({ choices: ["dense", "hybrid"] }),
        reranker_enabled: sel({ choices: ["true"] }),
      },
    });
    expect(ok.ok).toBe(true);
    if (ok.ok) {
      expect(ok.request.search_space).toMatchObject({
        parameters: { top_k: { minimum: 2, maximum: 8 }, retrieval_strategy: { choices: ["dense", "hybrid"] }, reranker_enabled: { choices: [true] } },
      });
    }
    const outOfRange = build({ searchSpace: "custom", params: { top_k: sel({ min: "0", max: "99" }) } });
    expect(outOfRange.ok).toBe(false);
    if (!outOfRange.ok) expect(outOfRange.errors["params.top_k"]).toMatch(/within/);
    const empty = build({ searchSpace: "custom", params: {} });
    expect(empty.ok).toBe(false);
    if (!empty.ok) expect(empty.errors.search_space).toBeDefined();
  });
  it("rejects parameters the application does not support", () => {
    const r = buildStartRequest({ ...initialForm, searchSpace: "custom", params: { top_k: { enabled: true, min: "", max: "", choices: [] } } }, params, ["chunk_size"]);
    expect(r.ok).toBe(false);
  });
});

describe("registered targets in the request", () => {
  const target = (t: Partial<TargetForm>): TargetForm => ({ ...emptyTarget, ...t });
  const TARGET_KEYS = ["application_id", "dataset_id", "dataset_version", "search_space_id", "search_space_version"];

  it("omits every target field by default (demo defaults preserved, never null)", () => {
    for (const r of [build({}), buildJobRequest(initialForm, params, supported)]) {
      expect(r.ok).toBe(true);
      if (r.ok) for (const k of TARGET_KEYS) expect(Object.keys(r.request)).not.toContain(k);
    }
  });

  it("sends only what was chosen: application and dataset with its pinned version (+ a custom space the application supports)", () => {
    const f = { ...initialForm, searchSpace: "custom" as const, params: { top_k: { enabled: true, min: "2", max: "6", choices: [] } }, target: target({ applicationId: "app-1", datasetId: "ds-1", datasetVersion: "2" }) };
    for (const r of [buildStartRequest(f, params, supported), buildJobRequest(f, params, supported)]) {
      expect(r.ok).toBe(true);
      if (r.ok) {
        expect(r.request).toMatchObject({ application_id: "app-1", dataset_id: "ds-1", dataset_version: 2, search_space: { parameters: { top_k: { minimum: 2, maximum: 6 } } } });
        expect(Object.keys(r.request)).not.toContain("search_space_id");
      }
    }
  });

  it("refuses the built-in demo search space together with a registered application (the backend would 400)", () => {
    const r = build({ target: target({ applicationId: "app-1" }) });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.errors.search_space).toMatch(/built-in demo search space/);
    // a registered dataset alone keeps the demo application and so the demo space
    expect(build({ target: target({ datasetId: "ds-1", datasetVersion: "1" }) }).ok).toBe(true);
  });

  it("a blank version leaves resolution to the backend (id only)", () => {
    const r = build({ target: target({ datasetId: "ds-1", datasetVersion: "" }) });
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.request.dataset_id).toBe("ds-1");
      expect(Object.keys(r.request)).not.toContain("dataset_version");
    }
  });

  it("a saved search space replaces the inline one and is pinned", () => {
    const f = { ...initialForm, searchSpace: "saved" as const, target: target({ applicationId: "app-1", searchSpaceId: "sp-1", searchSpaceVersion: "3", searchSpaceApplicationId: "app-1" }) };
    for (const r of [buildStartRequest(f, params, supported), buildJobRequest(f, params, supported)]) {
      expect(r.ok).toBe(true);
      if (r.ok) expect(r.request).toMatchObject({ search_space: "demo", search_space_id: "sp-1", search_space_version: 3, application_id: "app-1" });
    }
  });

  it("an unlinked saved search space fits any application, including the demo", () => {
    const r = build({ searchSpace: "saved", target: target({ searchSpaceId: "sp-1", searchSpaceVersion: "1", searchSpaceApplicationId: null }) });
    expect(r.ok).toBe(true);
  });

  it("refuses a saved search space linked to another application, before any request", () => {
    const r = build({ searchSpace: "saved", target: target({ applicationId: "app-1", searchSpaceId: "sp-1", searchSpaceVersion: "1", searchSpaceApplicationId: "app-2" }) });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.errors.search_space_id).toMatch(/linked to another application/);
    // linked to the built-in demo application, used with a registered one
    const demoLinked = build({ searchSpace: "saved", target: target({ applicationId: "app-1", searchSpaceId: "sp-1", searchSpaceApplicationId: "demo" }) });
    expect(demoLinked.ok).toBe(false);
    // linked to the demo application and no application chosen = the demo: fine
    const ok = build({ searchSpace: "saved", target: target({ searchSpaceId: "sp-1", searchSpaceApplicationId: "demo" }) });
    expect(ok.ok).toBe(true);
  });

  it("requires a saved search space to be chosen, and whole-number versions", () => {
    const none = build({ searchSpace: "saved" });
    expect(none.ok).toBe(false);
    if (!none.ok) expect(none.errors.search_space_id).toMatch(/Choose a saved search space/);
    const bad = build({ target: target({ datasetId: "ds-1", datasetVersion: "1.5" }) });
    expect(bad.ok).toBe(false);
    if (!bad.ok) expect(bad.errors.dataset_version).toMatch(/whole number/);
    const zero = build({ searchSpace: "saved", target: target({ searchSpaceId: "sp-1", searchSpaceVersion: "0" }) });
    expect(zero.ok).toBe(false);
  });

  it("an inline custom space and a saved id are mutually exclusive in the schema (as in the backend)", () => {
    const base = { name: "x", algorithm: "tpe", mode: "quality_first", objectives: null, max_trials: 5, max_seconds: null, max_cost: null, patience: null, seed: 0, top_n_for_validation: 3 };
    expect(StartRequest.safeParse({ ...base, search_space: { parameters: { top_k: null } }, search_space_id: "sp" }).success).toBe(false);
    expect(JobRequest.safeParse({ ...base, search_space: "demo", search_space_version: 2 }).success).toBe(false);
    expect(JobRequest.safeParse({ ...base, search_space: "demo", dataset_version: 2 }).success).toBe(false);
    expect(StartRequest.safeParse({ ...base, search_space: "demo", dataset_id: "d", dataset_version: 2 }).success).toBe(true);
  });

  it("loading a saved search space into the custom editor drops the by-reference selection", () => {
    const f = { ...initialForm, searchSpace: "saved" as const, target: target({ applicationId: "app-1", searchSpaceId: "sp-1", searchSpaceVersion: "2", searchSpaceApplicationId: "app-1" }) };
    const out = formFromSearchSpace(f, { parameters: { top_k: { minimum: 2, maximum: 6 } }, grid_points: 3 } as never, params);
    expect(out.searchSpace).toBe("custom");
    expect(out.target).toMatchObject({ applicationId: "app-1", searchSpaceId: "", searchSpaceVersion: "", searchSpaceApplicationId: null });
  });
});
