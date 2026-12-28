import { describe, expect, it } from "vitest";
import { fx } from "@/test/fixtures";
import { ParameterList } from "@/lib/api/schemas";
import { buildStartRequest, initialForm, type BuilderForm } from "./builder";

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
