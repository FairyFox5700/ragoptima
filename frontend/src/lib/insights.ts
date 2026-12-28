import type { Parameter, ParamValue, Trial } from "@/lib/api/schemas";
import { isActive } from "@/lib/registry";
import { mean, spearman } from "@/lib/stats";

export const SCORE_TARGET = "__score__";

export interface LevelStat {
  level: string;
  n: number;
  mean: number;
}

export interface ParamInsight {
  id: string;
  display_name: string;
  kind: "numeric" | "categorical";
  /** trials in which the parameter was active and the target was available */
  n: number;
  distinct: number;
  /** Spearman rank correlation between parameter value and target (numeric only) */
  rho: number | null;
  /** mean target per level (categorical / bool only) */
  levels: LevelStat[];
  /** max-min of level means (categorical) or |rho| (numeric); used for sorting only */
  effect: number;
  confidence: "insufficient" | "weak" | "moderate";
}

export function targetValue(t: Trial, target: string): number | null {
  if (target === SCORE_TARGET) return t.score;
  return t.metrics[target] ?? null;
}

/**
 * Descriptive, observational analysis of completed trials. This is NOT a causal or model-based
 * importance (no fANOVA/SHAP): optimizers sample adaptively, parameters are correlated, and trial
 * counts are small. Parameters are only analysed on trials where they are active (depends_on).
 */
export function analyzeParameters(trials: readonly Trial[], params: readonly Parameter[], target: string): ParamInsight[] {
  const done = trials.filter((t) => t.state === "complete");
  const out: ParamInsight[] = [];
  for (const p of params) {
    if (!p.tunable) continue;
    const rows: { v: ParamValue; y: number }[] = [];
    for (const t of done) {
      const y = targetValue(t, target);
      const v = t.config[p.id];
      if (y === null || v === undefined || !isActive(p, t.config, params)) continue;
      rows.push({ v, y });
    }
    const distinctVals = new Set(rows.map((r) => r.v)).size;
    const numeric = p.type === "int" || p.type === "float";
    const confidence: ParamInsight["confidence"] = rows.length < 8 || distinctVals < 2 ? "insufficient" : rows.length < 20 ? "weak" : "moderate";
    if (numeric) {
      const rho = distinctVals >= 2 ? spearman(rows.map((r) => Number(r.v)), rows.map((r) => r.y)) : null;
      out.push({ id: p.id, display_name: p.display_name, kind: "numeric", n: rows.length, distinct: distinctVals, rho, levels: [], effect: rho === null ? 0 : Math.abs(rho), confidence });
    } else {
      const by = new Map<string, number[]>();
      for (const r of rows) by.set(String(r.v), [...(by.get(String(r.v)) ?? []), r.y]);
      const levels = [...by.entries()].map(([level, ys]) => ({ level, n: ys.length, mean: mean(ys)! })).sort((a, b) => b.mean - a.mean);
      const effect = levels.length > 1 ? levels[0]!.mean - levels.at(-1)!.mean : 0;
      out.push({ id: p.id, display_name: p.display_name, kind: "categorical", n: rows.length, distinct: distinctVals, rho: null, levels, effect, confidence });
    }
  }
  return out;
}

/** Metric ids that exist on at least one completed trial. */
export function availableTargets(trials: readonly Trial[]): string[] {
  const ids = new Set<string>();
  for (const t of trials) if (t.state === "complete") for (const [k, v] of Object.entries(t.metrics)) if (v !== null) ids.add(k);
  return [...ids].sort();
}
