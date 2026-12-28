/**
 * Zod schemas for the RAGOptima backend contracts (backend milestone 1, `src/ragoptima/api/app.py`).
 * They are derived from the FastAPI handlers / pydantic models, and exercised against payloads
 * recorded from the real backend (e2e/fixtures).
 */
import { z } from "zod";
import "@/lib/zod-config";

export const ParamValue = z.union([z.boolean(), z.number(), z.string()]);
export type ParamValue = z.infer<typeof ParamValue>;
export const ConfigValues = z.record(z.string(), ParamValue);
export type ConfigValues = z.infer<typeof ConfigValues>;
export const Metrics = z.record(z.string(), z.number().nullable());
export type Metrics = z.infer<typeof Metrics>;

// ----------------------------------------------------------------------------- errors
export const ErrorEnvelope = z.object({
  error: z.object({
    code: z.string(),
    message: z.string(),
    /** e.g. `{errors: [...]}` for connector specs and dataset row problems */
    details: z.record(z.string(), z.unknown()).nullish(),
  }),
});

// ----------------------------------------------------------------------------- health / application
export const Health = z.object({
  status: z.string(),
  database: z.string(),
  version: z.string(),
  simulated: z.boolean(),
  adapter: z.object({ healthy: z.boolean(), simulated: z.boolean(), detail: z.string() }),
});
export type Health = z.infer<typeof Health>;

export const Capabilities = z.object({
  simulated: z.boolean(),
  supported_parameters: z.array(z.string()),
  unsupported_parameters: z.array(z.string()),
  requires_reindex: z.array(z.string()),
  per_request: z.array(z.string()),
  requires_infrastructure_change: z.array(z.string()),
  retrieval_methods: z.array(z.string()),
  embedding_providers: z.array(z.string()),
  generation_providers: z.array(z.string()),
});
export type Capabilities = z.infer<typeof Capabilities>;
/** Per-application capabilities add the reason each unsupported parameter is unsupported, and notes. */
export const CapabilitySet = Capabilities.extend({
  unsupported_reasons: z.record(z.string(), z.string()).optional(),
  notes: z.array(z.string()).optional(),
});
export type CapabilitySet = z.infer<typeof CapabilitySet>;

// ----------------------------------------------------------------------------- configuration
export const Parameter = z.object({
  id: z.string(),
  display_name: z.string(),
  category: z.string(),
  type: z.enum(["int", "float", "bool", "categorical"]),
  default: ParamValue,
  minimum: z.number().nullable(),
  maximum: z.number().nullable(),
  step: z.number().nullable(),
  choices: z.array(ParamValue).nullable(),
  tunable: z.boolean(),
  depends_on: z.record(z.string(), z.array(ParamValue)),
  requires_reindex: z.boolean(),
  description: z.string(),
  /** present since the catalog API: `builtin` or `custom` */
  source: z.string().optional(),
});
export type Parameter = z.infer<typeof Parameter>;
/**
 * `GET /api/configurations/parameters` returned a bare array in milestone 1 and returns a paginated
 * envelope (`{total, limit, offset, items}`) since the catalog API was merged. Accept both; the UI
 * always works with the plain array.
 */
export const ParameterList = z.union([
  z.array(Parameter),
  z.object({ items: z.array(Parameter) }).transform((page) => page.items),
]);

export const ValidateResponse = z.object({
  valid: z.boolean(),
  errors: z.array(z.string()),
  requires_reindex: z.boolean(),
  // catalog API additions (absent in milestone-1 payloads)
  warnings: z.array(z.string()).optional(),
  inactive_parameters: z.array(z.string()).optional(),
  unsupported_parameters: z.array(z.string()).optional(),
  infrastructure_parameters: z.array(z.string()).optional(),
  reindex_parameters: z.array(z.string()).optional(),
});
export type ValidateResponse = z.infer<typeof ValidateResponse>;

// ----------------------------------------------------------------------------- datasets
export const QualityIssue = z.object({
  kind: z.string(),
  severity: z.enum(["error", "warning"]),
  case_ids: z.array(z.string()),
  message: z.string(),
});
export const DatasetStats = z.object({
  dataset_id: z.string().optional(),
  name: z.string(),
  version: z.number(),
  content_hash: z.string(),
  n_cases: z.number(),
  /** demo statistics (milestone 1 and the catalog `demo` dataset) */
  n_documents: z.number().optional(),
  n_referenced_documents: z.number().optional(),
  partitions: z.record(z.string(), z.number()),
  unassigned: z.number().optional(),
  category_distribution: z.record(z.string(), z.number()),
  tag_counts: z.record(z.string(), z.number()).optional(),
  label_coverage: z.record(z.string(), z.number().nullable()).optional(),
  question_length: z.object({ min_words: z.number(), mean_words: z.number(), max_words: z.number() }).optional(),
  quality: z.object({
    n_cases: z.number(),
    category_distribution: z.record(z.string(), z.number()),
    issues: z.array(QualityIssue),
    n_errors: z.number().optional(),
    n_warnings: z.number().optional(),
  }),
  simulated: z.boolean(),
  notice: z.string().optional(),
});
export type DatasetStats = z.infer<typeof DatasetStats>;

// ----------------------------------------------------------------------------- evaluations
export const Evaluation = z.object({
  id: z.string(),
  kind: z.string(),
  partition: z.string(),
  study_id: z.string().nullable(),
  config_id: z.string(),
  metrics: Metrics,
  sample_sizes: z.record(z.string(), z.number()),
  n_cases: z.number(),
  n_errors: z.number(),
  cost: z.number(),
  simulated: z.boolean(),
  created_at: z.string(),
});
export type Evaluation = z.infer<typeof Evaluation>;
export const EvaluationList = z.object({ total: z.number(), items: z.array(Evaluation) });
export type EvaluationList = z.infer<typeof EvaluationList>;

// ----------------------------------------------------------------------------- optimization
export const ALGORITHMS = ["random", "grid", "tpe", "nsga2"] as const;
export const Algorithm = z.enum(ALGORITHMS);
export type Algorithm = z.infer<typeof Algorithm>;
export const MODES = ["quality_first", "cost_efficiency", "balanced"] as const;
export type Mode = (typeof MODES)[number];

export const Objective = z.object({
  metric: z.string().min(1),
  direction: z.enum(["maximize", "minimize"]),
  lower: z.number(),
  upper: z.number(),
  weight: z.number().positive(),
});
export type Objective = z.infer<typeof Objective>;
export const ObjectiveConstraint = z.object({
  metric: z.string().min(1),
  op: z.enum(["<=", "<", ">=", ">"]),
  threshold: z.number(),
});
export type ObjectiveConstraint = z.infer<typeof ObjectiveConstraint>;
export const ObjectiveSet = z.object({
  objectives: z.array(Objective).min(1),
  constraints: z.array(ObjectiveConstraint),
  explanation: z.string(),
});
export type ObjectiveSet = z.infer<typeof ObjectiveSet>;

export const ParamRange = z.object({
  minimum: z.number().nullable().optional(),
  maximum: z.number().nullable().optional(),
  choices: z.array(ParamValue).nullable().optional(),
});
export const SearchSpace = z.object({
  parameters: z.record(z.string(), ParamRange.nullable()),
  grid_points: z.number().int().min(2).optional(),
  max_grid_size: z.number().int().min(1).optional(),
});
export type SearchSpace = z.infer<typeof SearchSpace>;

export const MAX_API_TRIALS = 200;
/** `POST /api/jobs/optimization` (background) accepts up to 5000 trials and a week of wall-clock. */
export const MAX_JOB_TRIALS = 5000;
export const MAX_SYNC_SECONDS = 3600;
export const MAX_JOB_SECONDS = 604_800;

function requestSchema(maxTrials: number, maxSeconds: number) {
  return z
    .object({
      name: z.string().trim().min(1, "Name is required").max(120),
      algorithm: Algorithm,
      mode: z.enum(MODES).nullable(),
      objectives: ObjectiveSet.nullable(),
      search_space: z.union([z.literal("demo"), SearchSpace]),
      max_trials: z.number().int().min(1).max(maxTrials).nullable(),
      max_seconds: z.number().positive().max(maxSeconds).nullable(),
      max_cost: z.number().positive().nullable(),
      patience: z.number().int().min(1).nullable(),
      seed: z.number().int(),
      top_n_for_validation: z.number().int().min(1).max(10),
      // Optional registered targets of the caller's tenant. Omitted (never null) = the built-in simulated demo.
      application_id: z.string().min(1).max(64).optional(),
      dataset_id: z.string().min(1).max(64).optional(),
      dataset_version: z.number().int().min(1).optional(),
      search_space_id: z.string().min(1).max(64).optional(),
      search_space_version: z.number().int().min(1).optional(),
    })
    .superRefine((v, ctx) => {
    if (v.dataset_version !== undefined && v.dataset_id === undefined) {
      ctx.addIssue({ code: "custom", path: ["dataset_version"], message: "A dataset version needs a dataset." });
    }
    if (v.search_space_version !== undefined && v.search_space_id === undefined) {
      ctx.addIssue({ code: "custom", path: ["search_space_version"], message: "A search-space version needs a saved search space." });
    }
    if (v.search_space_id !== undefined && v.search_space !== "demo") {
      ctx.addIssue({ code: "custom", path: ["search_space_id"], message: "Give either an inline search space or a saved one, not both." });
    }
    if (v.max_trials === null && v.max_seconds === null && v.max_cost === null) {
      ctx.addIssue({ code: "custom", path: ["max_trials"], message: "Set at least one hard budget: trials, seconds or cost." });
    }
    if (v.mode === null && v.objectives === null) {
      ctx.addIssue({ code: "custom", path: ["objectives"], message: "Choose an optimization mode or define objectives." });
    }
    if (v.algorithm === "nsga2" && v.mode !== null) {
      ctx.addIssue({ code: "custom", path: ["mode"], message: "NSGA-II is multi-objective: pick no preset and define ≥ 2 objectives." });
    }
    if (v.algorithm === "nsga2" && v.mode === null && (v.objectives?.objectives.length ?? 0) < 2) {
      ctx.addIssue({ code: "custom", path: ["objectives"], message: "NSGA-II needs at least two objectives." });
    }
    });
}

/** Request body of POST /api/optimization/start (StartRequest, `extra="forbid"`, ≤ 200 trials, synchronous). */
export const StartRequest = requestSchema(MAX_API_TRIALS, MAX_SYNC_SECONDS);
export type StartRequest = z.infer<typeof StartRequest>;
/** Request body of POST /api/jobs/optimization (JobRequest, `extra="forbid"`, ≤ 5000 trials, background). */
export const JobRequest = requestSchema(MAX_JOB_TRIALS, MAX_JOB_SECONDS);
export type JobRequest = z.infer<typeof JobRequest>;

export const OptimizationResult = z.object({
  study_id: z.string(),
  status: z.string(),
  stop_reason: z.string().nullable(),
  n_trials: z.number(),
  baseline_score: z.number(),
  best_score: z.number().nullable(),
  improvement: z.number().nullable(),
  baseline_config: ConfigValues,
  winner_config: ConfigValues.nullable(),
  winner_config_id: z.string().nullable().optional(),
  selected_on: z.string(),
  total_search_cost: z.number(),
  holdout_improvement: z.number().nullable().optional(),
  simulated: z.boolean(),
  notice: z.string().optional(),
});
export type OptimizationResult = z.infer<typeof OptimizationResult>;

export const MetricComparison = z.object({
  metric: z.string(),
  baseline: z.number(),
  candidate: z.number(),
  delta: z.number(),
  ci_low: z.number(),
  ci_high: z.number(),
  n_pairs: z.number(),
  significant: z.boolean(),
  note: z.string(),
});
export type MetricComparison = z.infer<typeof MetricComparison>;

export const Regression = z.object({
  metric: z.string(),
  baseline: z.number(),
  candidate: z.number(),
  change: z.number(),
  reason: z.string(),
});
export const RegressionReport = z.object({
  has_regressions: z.boolean(),
  insufficient_data: z.boolean(),
  regressions: z.array(Regression),
  improvements: z.array(z.string()),
  summary: z.string(),
});
export type RegressionReport = z.infer<typeof RegressionReport>;

export const ConfigDiff = z.record(z.string(), z.object({ baseline: ParamValue.nullable(), candidate: ParamValue.nullable() }));
export type ConfigDiff = z.infer<typeof ConfigDiff>;

export const VerdictLevel = z.enum(["confirmed", "directional", "improved_with_regressions", "not_confirmed"]);
export type VerdictLevel = z.infer<typeof VerdictLevel>;
export const Verdict = z.object({ level: VerdictLevel, text: z.string() });
export type Verdict = z.infer<typeof Verdict>;

export const Budget = z.object({
  max_trials: z.number().nullable(),
  max_seconds: z.number().nullable(),
  max_cost: z.number().nullable(),
  patience: z.number().nullable(),
  min_delta: z.number().optional(),
  target_score: z.number().nullable().optional(),
});
export type Budget = z.infer<typeof Budget>;

export const StudySummary = z.object({
  n_trials: z.number().optional(),
  n_failed: z.number().optional(),
  n_cached: z.number().optional(),
  total_search_cost: z.number().optional(),
  baseline_score: z.number().optional(),
  stop_reason: z.string().optional(),
  strategy: z.string().optional(),
  baseline_config: ConfigValues.optional(),
  baseline_evaluation_id: z.string().optional(),
  selected_on: z.string().optional(),
  note: z.string().optional(),
  winner_config_id: z.string().optional(),
  winner_config: ConfigValues.optional(),
  winner_trial: z.number().optional(),
  winner_train_score: z.number().optional(),
  winner_validation_score: z.number().optional(),
  validated_improvement: z.boolean().optional(),
  holdout_evaluation_id: z.string().optional(),
  baseline_holdout_evaluation_id: z.string().optional(),
  holdout_improvement: z.number().optional(),
  config_diff: ConfigDiff.optional(),
  comparison: z.record(z.string(), MetricComparison).optional(),
  regressions: RegressionReport.optional(),
  verdict: Verdict.optional(),
  n_holdout_cases: z.number().optional(),
});
export type StudySummary = z.infer<typeof StudySummary>;

export const Study = z.object({
  id: z.string(),
  name: z.string(),
  algorithm: z.string(),
  status: z.string(),
  spec: z.object({
    name: z.string(),
    algorithm: z.string(),
    search_space: SearchSpace,
    objectives: ObjectiveSet,
    budget: Budget,
    seed: z.number(),
    top_n_for_validation: z.number(),
  }),
  baseline_config_id: z.string(),
  dataset_key: z.string(),
  simulated: z.boolean(),
  stop_reason: z.string().nullable(),
  summary: StudySummary.nullable(),
  created_at: z.string(),
  n_trials: z.number(),
});
export type Study = z.infer<typeof Study>;

export const Trial = z.object({
  id: z.string(),
  study_id: z.string(),
  number: z.number(),
  state: z.string(),
  config_id: z.string().nullable(),
  config: ConfigValues,
  config_hash: z.string().nullable(),
  partition: z.string().nullable(),
  metrics: Metrics,
  score: z.number().nullable(),
  feasible: z.boolean(),
  violations: z.array(z.string()),
  cost: z.number().nullable(),
  cached: z.boolean(),
  error: z.string().nullable(),
  created_at: z.string(),
});
export type Trial = z.infer<typeof Trial>;

export const TrialPage = z.object({ total: z.number(), limit: z.number(), offset: z.number(), items: z.array(Trial) });
export type TrialPage = z.infer<typeof TrialPage>;
export const BestTrials = z.object({ items: z.array(Trial), ranked_by: z.string() });
export type BestTrials = z.infer<typeof BestTrials>;

export const Pareto = z.object({
  metrics: z.array(z.string()),
  directions: z.array(z.enum(["maximize", "minimize"])),
  strategy: z.string(),
  note: z.string(),
  items: z.array(Trial),
});
export type Pareto = z.infer<typeof Pareto>;

export const Comparison = z.object({
  partition: z.string(),
  config_diff: ConfigDiff,
  metrics: z.record(z.string(), MetricComparison),
  regressions: RegressionReport,
  n_cases: z.number(),
  simulated: z.boolean(),
});
export type Comparison = z.infer<typeof Comparison>;

export const Report = z.object({
  study_id: z.string(),
  name: z.string(),
  status: z.string(),
  simulated: z.boolean(),
  notice: z.string(),
  algorithm: z.string(),
  budget: Budget,
  n_trials: z.number().nullable(),
  stop_reason: z.string().nullable(),
  total_search_cost: z.number().nullable(),
  strategy: z.string().nullable(),
  strategy_explanation: z.string(),
  objectives: ObjectiveSet,
  baseline: Metrics.nullable(),
  winner: z
    .object({ config: ConfigValues, config_id: z.string(), trial: z.number().nullable().optional(), validation: Metrics.nullable() })
    .nullable(),
  holdout: z.object({ baseline: Metrics, winner: Metrics, improvement_in_scalar_score: z.number().nullable() }).nullable(),
  comparison: z.record(z.string(), MetricComparison).nullable(),
  regressions: RegressionReport.nullable(),
  config_diff: ConfigDiff.nullable(),
  verdict: Verdict.nullable(),
  validated_improvement: z.boolean().nullable(),
  limitations: z.array(z.string()),
});
export type Report = z.infer<typeof Report>;

export const ExportRequest = z.object({
  format: z.enum(["json", "yaml"]),
  approved_by: z.string().trim().min(1, "Your name is required to approve an export").max(120),
});
export type ExportRequest = z.infer<typeof ExportRequest>;
export const ExportResult = z.object({
  study_id: z.string(),
  config_id: z.string(),
  format: z.enum(["json", "yaml"]),
  content: z.string(),
  approved_by: z.string(),
  holdout_evaluation_id: z.string(),
  holdout_regressions: z.array(Regression),
  simulated: z.boolean(),
  notice: z.string(),
});
export type ExportResult = z.infer<typeof ExportResult>;
