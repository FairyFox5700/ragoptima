import type { StartRequest } from "@/lib/api/schemas";

/**
 * Deterministic demo mode. It only pins the *inputs* (seed, budget, algorithm, objectives preset);
 * every number shown still comes from the backend. The backend is deterministic for a given
 * (seed, request), so the same demo request reproduces the same study results.
 */
export const DEMO_REQUEST: StartRequest = {
  name: "demo-tpe-seed0",
  algorithm: "tpe",
  mode: "quality_first",
  objectives: null,
  search_space: "demo",
  max_trials: 12,
  max_seconds: null,
  max_cost: null,
  patience: null,
  seed: 0,
  top_n_for_validation: 3,
};
