import { JobRequest, MAX_API_TRIALS, MAX_JOB_SECONDS, MAX_JOB_TRIALS, MAX_SYNC_SECONDS, StartRequest, type Algorithm, type Mode, type Objective, type ObjectiveConstraint, type Parameter, type ParamValue, type SearchSpace } from "@/lib/api/schemas";

/** Form state of the Experiment Builder. Numbers are kept as strings so partial input is representable. */
export interface ParamSelection {
  enabled: boolean;
  min: string;
  max: string;
  /** categorical / bool: selected candidate values (empty = all registry choices) */
  choices: string[];
}

/** Id of the built-in simulated application (what a study targets when no `application_id` is sent). */
export const DEMO_APPLICATION_ID = "demo";

/**
 * Optional registered targets. Empty strings mean "not chosen": the request then omits the field and the backend
 * uses its built-in demo for that part (unchanged behaviour). Versions are strings so partial input is representable.
 */
export interface TargetForm {
  applicationId: string;
  datasetId: string;
  /** "" = let the backend resolve the dataset's current version (it pins it for a job at submit time) */
  datasetVersion: string;
  searchSpaceId: string;
  searchSpaceVersion: string;
  /** application the chosen saved search space is linked to (null = usable with any application) */
  searchSpaceApplicationId: string | null;
}

export const emptyTarget: TargetForm = { applicationId: "", datasetId: "", datasetVersion: "", searchSpaceId: "", searchSpaceVersion: "", searchSpaceApplicationId: null };

export interface BuilderForm {
  name: string;
  algorithm: Algorithm;
  /** "custom" -> use `objectives` instead of a preset */
  mode: Mode | "custom";
  objectives: { metric: string; direction: Objective["direction"]; lower: string; upper: string; weight: string }[];
  constraints: { metric: string; op: ObjectiveConstraint["op"]; threshold: string }[];
  /** "saved" -> run against `target.searchSpaceId`/`searchSpaceVersion` instead of an inline space */
  searchSpace: "demo" | "custom" | "saved";
  gridPoints: string;
  params: Record<string, ParamSelection>;
  maxTrials: string;
  maxSeconds: string;
  maxCost: string;
  patience: string;
  seed: string;
  topN: string;
  target: TargetForm;
}

export const initialForm: BuilderForm = {
  name: "legal-rag-study",
  algorithm: "tpe",
  mode: "quality_first",
  objectives: [],
  constraints: [],
  searchSpace: "demo",
  gridPoints: "3",
  params: {},
  maxTrials: "30",
  maxSeconds: "",
  maxCost: "",
  patience: "",
  seed: "0",
  topN: "3",
  target: emptyTarget,
};

export type FormErrors = Record<string, string>;
export type BuildResult = { ok: true; request: StartRequest } | { ok: false; errors: FormErrors };
export type JobBuildResult = { ok: true; request: JobRequest } | { ok: false; errors: FormErrors };
export type SpaceBuildResult = { ok: true; space: SearchSpace } | { ok: false; errors: FormErrors };

function num(s: string): number | null | "bad" {
  const t = s.trim();
  if (t === "") return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : "bad";
}

function coerceChoice(p: Parameter, raw: string): ParamValue {
  if (p.type === "bool") return raw === "true";
  if (p.type === "categorical") {
    const match = p.choices?.find((c) => String(c) === raw);
    return match ?? raw;
  }
  return Number(raw);
}

/**
 * The custom search-space selection of the form as a backend `SearchSpace` (the same object
 * `POST /api/search-spaces` stores and `StartRequest.search_space` accepts).
 */
function spaceFromForm(form: BuilderForm, registry: readonly Parameter[], supported: readonly string[] | null, errors: FormErrors): SearchSpace {
  const parameters: SearchSpace["parameters"] = {};
  for (const p of registry) {
    const sel = form.params[p.id];
    if (!sel?.enabled) continue;
    if (supported && !supported.includes(p.id)) {
      errors[`params.${p.id}`] = `${p.display_name} is not supported by the connected application.`;
      continue;
    }
    if (p.type === "int" || p.type === "float") {
      const lo = num(sel.min);
      const hi = num(sel.max);
      if (lo === "bad" || hi === "bad") errors[`params.${p.id}`] = "Range bounds must be numbers.";
      else if (lo !== null && hi !== null && lo > hi) errors[`params.${p.id}`] = "Minimum is greater than maximum.";
      else if ((lo !== null && p.minimum !== null && lo < p.minimum) || (hi !== null && p.maximum !== null && hi > p.maximum)) errors[`params.${p.id}`] = `Range must stay within [${p.minimum}, ${p.maximum}].`;
      else parameters[p.id] = lo === null && hi === null ? null : { minimum: lo, maximum: hi };
    } else {
      parameters[p.id] = sel.choices.length > 0 ? { choices: sel.choices.map((c) => coerceChoice(p, c)) } : null;
    }
  }
  if (Object.keys(parameters).length === 0 && !Object.keys(errors).some((k) => k.startsWith("params."))) errors.search_space = "Select at least one parameter to tune.";
  const gp = num(form.gridPoints);
  if (form.algorithm === "grid" && (gp === null || gp === "bad" || !Number.isInteger(gp) || gp < 2)) errors.grid_points = "Grid points must be a whole number ≥ 2.";
  return { parameters, grid_points: typeof gp === "number" && gp >= 2 ? gp : 3 };
}

/** Validates only the search-space part of the form (used to validate/save a search space on its own). */
export function buildSearchSpace(form: BuilderForm, registry: readonly Parameter[], supported: readonly string[] | null): SpaceBuildResult {
  const errors: FormErrors = {};
  const space = spaceFromForm({ ...form, algorithm: "tpe" }, registry, supported, errors);
  return Object.keys(errors).length > 0 ? { ok: false, errors } : { ok: true, space };
}

/** Loads a stored search space into the form's custom selection (parameters not mentioned stay disabled). */
export function formFromSearchSpace(form: BuilderForm, space: SearchSpace, registry: readonly Parameter[]): BuilderForm {
  const params: Record<string, ParamSelection> = {};
  for (const p of registry) {
    if (!(p.id in space.parameters)) continue;
    const r = space.parameters[p.id];
    params[p.id] = {
      enabled: true,
      min: r?.minimum !== null && r?.minimum !== undefined ? String(r.minimum) : p.minimum !== null ? String(p.minimum) : "",
      max: r?.maximum !== null && r?.maximum !== undefined ? String(r.maximum) : p.maximum !== null ? String(p.maximum) : "",
      choices: (r?.choices ?? []).map(String),
    };
  }
  return { ...form, searchSpace: "custom", params, gridPoints: String(space.grid_points ?? form.gridPoints), target: { ...form.target, searchSpaceId: "", searchSpaceVersion: "", searchSpaceApplicationId: null } };
}

export function buildJobRequest(form: BuilderForm, registry: readonly Parameter[], supported: readonly string[] | null): JobBuildResult {
  const r = buildRequest(form, registry, supported, true);
  return r as JobBuildResult;
}

export function buildStartRequest(form: BuilderForm, registry: readonly Parameter[], supported: readonly string[] | null): BuildResult {
  return buildRequest(form, registry, supported, false) as BuildResult;
}

function buildRequest(form: BuilderForm, registry: readonly Parameter[], supported: readonly string[] | null, background: boolean): { ok: true; request: StartRequest | JobRequest } | { ok: false; errors: FormErrors } {
  const errors: FormErrors = {};
  const maxTrialsCap = background ? MAX_JOB_TRIALS : MAX_API_TRIALS;
  const maxSecondsCap = background ? MAX_JOB_SECONDS : MAX_SYNC_SECONDS;
  const toNum = (key: string, raw: string, label: string, opts: { required?: boolean } = {}) => {
    const v = num(raw);
    if (v === "bad") {
      errors[key] = `${label} must be a number.`;
      return null;
    }
    if (v === null && opts.required) errors[key] = `${label} is required.`;
    return v;
  };

  const maxTrials = toNum("max_trials", form.maxTrials, "Max trials");
  if (maxTrials !== null && (!Number.isInteger(maxTrials) || maxTrials < 1 || maxTrials > maxTrialsCap)) errors.max_trials = `Max trials must be a whole number between 1 and ${maxTrialsCap}.`;
  const maxSeconds = toNum("max_seconds", form.maxSeconds, "Max seconds");
  if (maxSeconds !== null && (maxSeconds <= 0 || maxSeconds > maxSecondsCap)) errors.max_seconds = `Max seconds must be in (0, ${maxSecondsCap}].`;
  const maxCost = toNum("max_cost", form.maxCost, "Max cost");
  if (maxCost !== null && maxCost <= 0) errors.max_cost = "Max cost must be positive.";
  const patience = toNum("patience", form.patience, "Patience");
  if (patience !== null && (!Number.isInteger(patience) || patience < 1)) errors.patience = "Patience must be a whole number ≥ 1.";
  const seed = toNum("seed", form.seed, "Seed", { required: true });
  if (seed !== null && !Number.isInteger(seed)) errors.seed = "Seed must be a whole number.";
  const topN = toNum("top_n", form.topN, "Validation shortlist", { required: true });
  if (topN !== null && (!Number.isInteger(topN) || topN < 1 || topN > 10)) errors.top_n = "Shortlist size must be between 1 and 10.";

  let objectives: StartRequest["objectives"] = null;
  if (form.mode === "custom") {
    const objs: Objective[] = [];
    form.objectives.forEach((o, i) => {
      const lower = num(o.lower);
      const upper = num(o.upper);
      const weight = num(o.weight);
      if (!o.metric) errors[`objectives.${i}.metric`] = "Choose a metric.";
      if (lower === null || lower === "bad") errors[`objectives.${i}.lower`] = "Lower bound must be a number.";
      if (upper === null || upper === "bad") errors[`objectives.${i}.upper`] = "Upper bound must be a number.";
      if (typeof lower === "number" && typeof upper === "number" && upper <= lower) errors[`objectives.${i}.upper`] = "Upper must be greater than lower.";
      if (weight === null || weight === "bad" || weight <= 0) errors[`objectives.${i}.weight`] = "Weight must be > 0.";
      if (typeof lower === "number" && typeof upper === "number" && typeof weight === "number" && o.metric) objs.push({ metric: o.metric, direction: o.direction, lower, upper, weight });
    });
    if (new Set(form.objectives.map((o) => o.metric)).size !== form.objectives.length) errors.objectives = "Each metric can only be an objective once.";
    const cons: ObjectiveConstraint[] = [];
    form.constraints.forEach((c, i) => {
      const t = num(c.threshold);
      if (!c.metric) errors[`constraints.${i}.metric`] = "Choose a metric.";
      if (t === null || t === "bad") errors[`constraints.${i}.threshold`] = "Threshold must be a number.";
      else if (c.metric) cons.push({ metric: c.metric, op: c.op, threshold: t });
    });
    if (form.objectives.length === 0) errors.objectives = "Add at least one objective (NSGA-II needs two).";
    objectives = { objectives: objs, constraints: cons, explanation: "Custom objectives defined in the Experiment Builder." };
  }

  let searchSpace: StartRequest["search_space"] = "demo";
  if (form.searchSpace === "custom") {
    searchSpace = spaceFromForm(form, registry, supported, errors);
  }

  // Registered targets: only what was chosen is sent; everything else stays the built-in demo.
  const t = form.target;
  const target: { application_id?: string; dataset_id?: string; dataset_version?: number; search_space_id?: string; search_space_version?: number } = {};
  const version = (raw: string, key: "dataset_version" | "search_space_version", label: string): number | undefined => {
    if (raw.trim() === "") return undefined;
    const n = Number(raw);
    if (!Number.isInteger(n) || n < 1) {
      errors[key] = `${label} version must be a whole number ≥ 1.`;
      return undefined;
    }
    return n;
  };
  if (t.applicationId) target.application_id = t.applicationId;
  if (t.datasetId) {
    target.dataset_id = t.datasetId;
    const v = version(t.datasetVersion, "dataset_version", "Dataset");
    if (v !== undefined) target.dataset_version = v;
  }
  if (form.searchSpace === "saved") {
    if (!t.searchSpaceId) errors.search_space_id = "Choose a saved search space, or switch to the built-in demo space or a custom selection.";
    else {
      target.search_space_id = t.searchSpaceId;
      const v = version(t.searchSpaceVersion, "search_space_version", "Search-space");
      if (v !== undefined) target.search_space_version = v;
      if (t.searchSpaceApplicationId && t.searchSpaceApplicationId !== (t.applicationId || DEMO_APPLICATION_ID)) {
        errors.search_space_id = "This search space is linked to another application. Choose one linked to the selected application, or an unlinked one.";
      }
    }
  }

  if (Object.keys(errors).length === 0 && t.applicationId && form.searchSpace === "demo") {
    // recorded backend behaviour: the built-in demo space names every registry parameter, which a registered
    // application normally does not map (400 "invalid search space: …: not supported by this application")
    errors.search_space = "The built-in demo search space names parameters a registered application does not support. Choose “Custom selection” (limited to what the application supports) or a saved search space.";
  }

  if (Object.keys(errors).length > 0) return { ok: false, errors };

  const candidate = {
    name: form.name,
    algorithm: form.algorithm,
    mode: form.mode === "custom" ? null : form.mode,
    objectives,
    search_space: searchSpace,
    max_trials: maxTrials,
    max_seconds: maxSeconds,
    max_cost: maxCost,
    patience,
    seed: seed ?? 0,
    top_n_for_validation: topN ?? 3,
    ...target,
  };
  const parsed = (background ? JobRequest : StartRequest).safeParse(candidate);
  if (!parsed.success) {
    const e: FormErrors = {};
    for (const issue of parsed.error.issues) e[String(issue.path[0] ?? "form")] ??= issue.message;
    return { ok: false, errors: e };
  }
  return { ok: true, request: parsed.data };
}
