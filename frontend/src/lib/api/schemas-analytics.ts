/**
 * Zod contracts for the analytics API (docs/ANALYTICS.md): parameter importance, sensitivity,
 * recommendations, paired comparisons and the composed analytics report.
 * Everything here is computed by the backend from train-partition trials only; the UI never recomputes it.
 */
import { z } from "zod";
import "@/lib/zod-config";
import { ConfigDiff } from "./schemas";
import { pageOf } from "./schemas-catalog";

const num = z.number().nullable();

function envelope<R extends z.ZodType>(result: R) {
  return z.object({
    analysis_id: z.string(),
    study_id: z.string(),
    kind: z.string(),
    cached: z.boolean(),
    created_at: z.string(),
    params: z.record(z.string(), z.unknown()),
    result,
  });
}

export const ANALYSIS_TARGET_SCORE = "score";

const Meta = z.object({ data_scope: z.string(), sampling: z.string(), n_trials_total: z.number() }).partial();

// ----------------------------------------------------------------------------- parameter importance
export const ImportanceParam = z.object({
  param: z.string(),
  kind: z.string(),
  rank: z.number().nullable(),
  n_active: z.number(),
  n_levels: z.number(),
  effect: num,
  eta2: num,
  effect_ci: z.array(z.number()).nullable(),
  p_value: num,
  p_adjusted: num,
  normalized: num,
  permutation_importance: num,
  permutation_se: num,
  confidence: z.string(),
  notes: z.array(z.string()),
});
export type ImportanceParam = z.infer<typeof ImportanceParam>;
export const ImportanceResult = z.object({
  target: z.string(),
  higher_is_better: z.boolean(),
  n_trials: z.number(),
  min_samples: z.number(),
  insufficient_data: z.boolean(),
  parameters: z.array(ImportanceParam),
  constant_params: z.array(z.string()),
  surrogate_oob_r2: num,
  method_agreement: num,
  sampling: z.string(),
  methods: z.array(z.string()),
  warnings: z.array(z.string()),
  caveats: z.array(z.string()),
  meta: Meta.optional(),
});
export const ImportanceAnalysis = envelope(ImportanceResult);
export type ImportanceAnalysis = z.infer<typeof ImportanceAnalysis>;

// ----------------------------------------------------------------------------- sensitivity
export const SensitivityParam = z.object({
  param: z.string(),
  kind: z.string(),
  n_active: z.number(),
  profile: z.array(
    z.object({ label: z.string(), n: z.number(), mean: num, se: num, trial_ids: z.array(z.number()) }),
  ),
  effect_range: num,
  normalized_effect: num,
  best_level: z.string().nullable(),
  trend: z.string(),
  spearman: num,
  spearman_p_adjusted: num,
  reliable: z.boolean(),
  n_one_factor_pairs: z.number(),
  notes: z.array(z.string()),
});
export const SensitivityResult = z.object({
  target: z.string(),
  higher_is_better: z.boolean(),
  n_trials: z.number(),
  insufficient_data: z.boolean(),
  parameters: z.array(SensitivityParam),
  warnings: z.array(z.string()),
  caveats: z.array(z.string()),
});
export const SensitivityAnalysis = envelope(SensitivityResult);
export type SensitivityAnalysis = z.infer<typeof SensitivityAnalysis>;

// ----------------------------------------------------------------------------- recommendations
export const Recommendation = z.object({
  id: z.string(),
  kind: z.string(),
  title: z.string(),
  statement: z.string(),
  suggested_action: z.string(),
  confidence: z.string(),
  evidence: z.object({
    supporting_trial_ids: z.array(z.number()),
    comparison_trial_ids: z.array(z.number()),
    n_supporting: z.number(),
    n_comparison: z.number(),
    truncated: z.boolean(),
    param: z.string().nullable(),
    params: z.array(z.string()),
    metric: z.string().nullable(),
    statistic: z.string().nullable(),
    effect: num,
    p_value: num,
  }),
  caveats: z.array(z.string()),
  causal_claim: z.boolean(),
});
export type Recommendation = z.infer<typeof Recommendation>;
export const RecommendationsResult = z.object({
  target: z.string(),
  n_trials: z.number(),
  n_failed_trials: z.number(),
  insufficient_data: z.boolean(),
  recommendations: z.array(Recommendation),
  warnings: z.array(z.string()),
  disclaimer: z.string(),
  data_scope: z.string(),
  uses_holdout: z.boolean(),
  sampling: z.string(),
});
export const RecommendationsAnalysis = envelope(RecommendationsResult);
export type RecommendationsAnalysis = z.infer<typeof RecommendationsAnalysis>;

export interface AnalysisQuery {
  target?: string;
  min_samples?: number;
  seed?: number;
  refresh?: boolean;
}

// ----------------------------------------------------------------------------- paired comparison
export const PairedMetric = z.object({
  metric: z.string(),
  baseline: z.number(),
  candidate: z.number(),
  delta: z.number(),
  ci_low: z.number(),
  ci_high: z.number(),
  n_pairs: z.number(),
  significant: z.boolean(),
  note: z.string(),
  p_value: num.optional(),
  p_adjusted: num.optional(),
  significant_adjusted: z.boolean().optional(),
  effect_size: num.optional(),
  outcome: z.string().optional(),
});
export type PairedMetric = z.infer<typeof PairedMetric>;
export const RegressionFinding = z.object({
  metric: z.string(),
  scope: z.string(),
  status: z.string(),
  severity: z.string(),
  baseline: z.number(),
  candidate: z.number(),
  worse_by: z.number(),
  tolerance: num,
  ci: z.array(z.number()).nullable(),
  n: z.number(),
  reason: z.string(),
});
export const PairedComparison = z.object({
  comparison_id: z.string(),
  study_id: z.string(),
  cached: z.boolean(),
  created_at: z.string(),
  baseline_evaluation_id: z.string(),
  candidate_evaluation_id: z.string(),
  baseline_config_id: z.string(),
  candidate_config_id: z.string(),
  partition: z.string(),
  config_diff: ConfigDiff,
  n_paired: z.number(),
  n_unpaired_baseline: z.number(),
  n_unpaired_candidate: z.number(),
  confidence_level: z.number(),
  metrics: z.record(z.string(), PairedMetric),
  aggregate_delta: z.record(z.string(), z.object({ baseline: num, candidate: num, delta: num })),
  regression: z.object({
    has_regressions: z.boolean(),
    has_critical: z.boolean(),
    insufficient_data: z.boolean(),
    findings: z.array(RegressionFinding),
  }),
  confidence: z.string(),
  summary: z.string(),
  warnings: z.array(z.string()),
  caveats: z.array(z.string()),
});
export type PairedComparison = z.infer<typeof PairedComparison>;
export const ComparisonListItem = z.object({
  comparison_id: z.string(),
  study_id: z.string(),
  baseline_evaluation_id: z.string(),
  candidate_evaluation_id: z.string(),
  summary: z.string(),
  created_at: z.string(),
});
export const ComparisonList = pageOf(ComparisonListItem);
export type ComparisonList = z.infer<typeof ComparisonList>;

/** Body of POST /api/comparisons (CompareRequest). */
export const CompareRequest = z.object({
  baseline_evaluation_id: z.string().min(1, "Choose a baseline evaluation"),
  candidate_evaluation_id: z.string().min(1, "Choose a candidate evaluation"),
  seed: z.number().int().min(0),
  min_pairs: z.number().int().min(2).max(10_000),
  confidence: z.number().gt(0).lt(1),
  by_category: z.boolean(),
});
export type CompareRequest = z.infer<typeof CompareRequest>;

// ----------------------------------------------------------------------------- composed analytics report
export const ReportAnalytics = z.object({
  analysis_id: z.string(),
  study_id: z.string(),
  kind: z.string(),
  cached: z.boolean(),
  created_at: z.string(),
  params: z.record(z.string(), z.unknown()),
  result: z.object({
    study_report: z.record(z.string(), z.unknown()),
    analytics: z.record(z.string(), z.unknown()),
    analysis_ids: z.record(z.string(), z.string()),
    data_scopes: z.record(z.string(), z.string()),
    limitations: z.array(z.string()),
  }),
});
export type ReportAnalytics = z.infer<typeof ReportAnalytics>;
