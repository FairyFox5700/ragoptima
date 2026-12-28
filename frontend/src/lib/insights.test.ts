import { describe, expect, it } from "vitest";
import { fx } from "@/test/fixtures";
import { ParameterList, TrialPage } from "@/lib/api/schemas";
import { analyzeParameters, availableTargets, SCORE_TARGET } from "./insights";

const params = ParameterList.parse(fx.parameters);
const trials = TrialPage.parse(fx.trials).items;

describe("analyzeParameters (descriptive, from real trials)", () => {
  const res = analyzeParameters(trials, params, SCORE_TARGET);
  const get = (id: string) => res.find((r) => r.id === id)!;

  it("returns one insight per tunable parameter", () => expect(res).toHaveLength(params.filter((p) => p.tunable).length));

  it("numeric: Spearman matches an independent computation", () => {
    const x = trials.map((t) => Number(t.config.chunk_size));
    const y = trials.map((t) => t.score as number);
    // independent: rank-correlate by sorting
    const rank = (a: number[]) => a.map((v) => a.filter((w) => w < v).length + (a.filter((w) => w === v).length + 1) / 2);
    const rx = rank(x), ry = rank(y);
    const mx = rx.reduce((a, b) => a + b) / rx.length, my = ry.reduce((a, b) => a + b) / ry.length;
    const num = rx.reduce((s, v, i) => s + (v - mx) * (ry[i]! - my), 0);
    const den = Math.sqrt(rx.reduce((s, v) => s + (v - mx) ** 2, 0) * ry.reduce((s, v) => s + (v - my) ** 2, 0));
    expect(get("chunk_size").rho).toBeCloseTo(num / den, 10);
    expect(get("chunk_size").n).toBe(trials.length);
  });

  it("categorical: level means are plain averages of the trials in each level", () => {
    const lv = get("retrieval_strategy").levels;
    for (const l of lv) {
      const ys = trials.filter((t) => t.config.retrieval_strategy === l.level).map((t) => t.score as number);
      expect(l.n).toBe(ys.length);
      expect(l.mean).toBeCloseTo(ys.reduce((a, b) => a + b, 0) / ys.length, 12);
    }
  });

  it("parameters are analysed only where active (bm25_weight needs hybrid)", () => {
    const hybrid = trials.filter((t) => t.config.retrieval_strategy === "hybrid").length;
    expect(get("bm25_weight").n).toBe(hybrid);
  });

  it("small samples are flagged, never presented as strong evidence", () => {
    expect(res.every((r) => r.confidence !== "moderate")).toBe(true);
    expect(get("chunk_size").confidence).toBe("insufficient");
  });

  it("targets are the metric ids present on trials", () => {
    expect(availableTargets(trials)).toContain("answer_correctness");
  });
});
