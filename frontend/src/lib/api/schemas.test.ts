import { describe, expect, it } from "vitest";
import { fx } from "@/test/fixtures";
import {
  BestTrials, Capabilities, Comparison, DatasetStats, Evaluation, EvaluationList, ExportResult, Health, OptimizationResult,
  ParameterList, Pareto, Report, StartRequest, Study, TrialPage, ValidateResponse,
} from "./schemas";

describe("contract: schemas accept payloads recorded from the real backend", () => {
  const cases: [string, { parse: (v: unknown) => unknown }, unknown][] = [
    ["GET /health", Health, fx.health],
    ["GET /api/application/capabilities", Capabilities, fx.capabilities],
    ["GET /api/configurations/parameters", ParameterList, fx.parameters],
    ["POST /api/configurations/validate (ok)", ValidateResponse, fx.validateOk],
    ["POST /api/configurations/validate (bad)", ValidateResponse, fx.validateBad],
    ["GET /api/datasets/demo/statistics", DatasetStats, fx.datasetStats],
    ["POST /api/evaluations/baseline", Evaluation, fx.baselineRun],
    ["GET /api/evaluations", EvaluationList, fx.evaluations],
    ["POST /api/optimization/start", OptimizationResult, fx.start],
    ["GET /api/optimization/{id} (tpe)", Study, fx.study],
    ["GET /api/optimization/{id} (nsga2)", Study, fx.studyNsga2],
    ["GET /api/optimization/{id}/trials", TrialPage, fx.trials],
    ["GET /api/optimization/{id}/trials (nsga2)", TrialPage, fx.trialsNsga2],
    ["GET /api/optimization/{id}/best-trials", BestTrials, fx.best],
    ["GET /api/optimization/{id}/pareto-frontier", Pareto, fx.pareto],
    ["GET /api/optimization/{id}/pareto-frontier (nsga2)", Pareto, fx.paretoNsga2],
    ["GET /api/optimization/{id}/comparison", Comparison, fx.comparison],
    ["GET /api/reports/{id}", Report, fx.report],
    ["GET /api/reports/{id} (nsga2)", Report, fx.reportNsga2],
    ["POST /api/optimization/{id}/export", ExportResult, fx.exportResult],
  ];
  it.each(cases)("%s", (_name, schema, payload) => {
    expect(() => schema.parse(payload)).not.toThrow();
  });

  it("GET /api/configurations/parameters: the paginated envelope of the merged backend parses to the same array", () => {
    const params = ParameterList.parse(fx.parameters);
    const page = { total: params.length, limit: 50, offset: 0, sort: "dependency_order", order: "asc",
      items: params.map((p) => ({ ...p, source: "builtin", dependents: [], constraints: [], grid_size_hint: 3 })) };
    // the envelope's catalog metadata (`source`) is kept; everything else is identical to the bare array
    expect(ParameterList.parse(page)).toEqual(params.map((p) => ({ ...p, source: "builtin" })));
  });

  it("rejects a drifted payload", () => {
    expect(Health.safeParse({ ...fx.health, version: 3 }).success).toBe(false);
    expect(Study.safeParse({ ...fx.study, n_trials: "6" }).success).toBe(false);
  });
});

describe("StartRequest mirrors the backend's rules", () => {
  const ok = { name: "x", algorithm: "tpe", mode: "quality_first", objectives: null, search_space: "demo", max_trials: 10, max_seconds: null, max_cost: null, patience: null, seed: 0, top_n_for_validation: 3 } as const;
  it("accepts a valid request", () => expect(StartRequest.safeParse(ok).success).toBe(true));
  it("requires a hard budget", () => expect(StartRequest.safeParse({ ...ok, max_trials: null }).success).toBe(false));
  it("caps trials at 200", () => {
    expect(StartRequest.safeParse({ ...ok, max_trials: 201 }).success).toBe(false);
    expect(StartRequest.safeParse({ ...ok, max_trials: 200 }).success).toBe(true);
  });
  it("needs a mode or objectives", () => expect(StartRequest.safeParse({ ...ok, mode: null }).success).toBe(false));
  it("NSGA-II needs ≥ 2 objectives and no preset", () => {
    const o = { metric: "answer_correctness", direction: "maximize", lower: 0, upper: 1, weight: 1 } as const;
    expect(StartRequest.safeParse({ ...ok, algorithm: "nsga2" }).success).toBe(false);
    expect(StartRequest.safeParse({ ...ok, algorithm: "nsga2", mode: null, objectives: { objectives: [o], constraints: [], explanation: "" } }).success).toBe(false);
    expect(StartRequest.safeParse({ ...ok, algorithm: "nsga2", mode: null, objectives: { objectives: [o, { ...o, metric: "cost_per_query", direction: "minimize" }], constraints: [], explanation: "" } }).success).toBe(true);
  });
});
