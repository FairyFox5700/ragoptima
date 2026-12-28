/**
 * Zod contracts for the platform API: background jobs (docs/API.md "Background jobs") and the studies list.
 *
 * `GET /api/studies` is being added by a sibling backend change and was not merged when this was written.
 * The contract below is the *expected* one (the same `{total, limit, offset, items}` envelope every list
 * endpoint uses, rows = the study header fields of `GET /api/optimization/{id}`); extra fields are ignored,
 * and the UI falls back to browser-remembered ids when the route does not exist (see `isMissingEndpoint`).
 */
import { z } from "zod";
import "@/lib/zod-config";
import { pageOf } from "./schemas-catalog";

// ----------------------------------------------------------------------------- jobs
export const JOB_STATUSES = ["queued", "running", "paused", "succeeded", "failed", "cancelled"] as const;
export const TERMINAL_JOB_STATUSES: readonly string[] = ["succeeded", "failed", "cancelled"];

export const Job = z.object({
  id: z.string(),
  tenant_id: z.string(),
  kind: z.string(),
  status: z.string(),
  /** `pausing` / `cancelling` while a cooperative request is pending */
  display_status: z.string(),
  control: z.string(),
  study_id: z.string().nullable(),
  attempt: z.number(),
  max_attempts: z.number(),
  progress: z.record(z.string(), z.unknown()),
  result: z.record(z.string(), z.unknown()).nullable(),
  error: z.unknown().nullable(),
  idempotency_key: z.string().nullable(),
  submitted_by: z.string().nullish(),
  created_at: z.string(),
  updated_at: z.string(),
  started_at: z.string().nullable(),
  finished_at: z.string().nullable(),
  heartbeat_at: z.string().nullable(),
  links: z.record(z.string(), z.string()),
  /** only on POST /api/jobs/optimization: false when an existing job answered the idempotency key */
  created: z.boolean().optional(),
});
export type Job = z.infer<typeof Job>;
export const JobPage = pageOf(Job);
export type JobPage = z.infer<typeof JobPage>;

export function isTerminal(job: Pick<Job, "status">): boolean {
  return TERMINAL_JOB_STATUSES.includes(job.status);
}

/** Which controls the job lifecycle allows right now (docs/API.md state diagram). */
export function jobActions(job: Pick<Job, "status" | "control">): { pause: boolean; resume: boolean; cancel: boolean } {
  const pending = job.control !== "none";
  return {
    pause: (job.status === "queued" || job.status === "running") && !pending,
    resume: job.status === "paused" || (job.status === "running" && job.control === "pause"),
    cancel: ["queued", "running", "paused"].includes(job.status) && job.control !== "cancel",
  };
}

export function jobProgress(job: Pick<Job, "progress">): { trials: number | null; best: number | null } {
  const t = job.progress["trials_this_attempt"];
  const b = job.progress["best_score_this_attempt"];
  return { trials: typeof t === "number" ? t : null, best: typeof b === "number" ? b : null };
}

// ----------------------------------------------------------------------------- studies list (expected contract)
export const StudyListItem = z.object({
  id: z.string(),
  name: z.string(),
  algorithm: z.string(),
  status: z.string(),
  created_at: z.string(),
  updated_at: z.string().nullish(),
  tenant_id: z.string().nullish(),
  n_trials: z.number().nullish(),
  stop_reason: z.string().nullish(),
  simulated: z.boolean().nullish(),
  // registered targets the study ran against (null = the built-in demo)
  application_id: z.string().nullish(),
  dataset_id: z.string().nullish(),
  dataset_version: z.number().nullish(),
  search_space_id: z.string().nullish(),
  baseline_score: z.number().nullish(),
  winner_validation_score: z.number().nullish(),
  holdout_improvement: z.number().nullish(),
  verdict: z.string().nullish(),
  links: z.record(z.string(), z.string()).nullish(),
});
export type StudyListItem = z.infer<typeof StudyListItem>;
export const StudyPage = pageOf(StudyListItem);
export type StudyPage = z.infer<typeof StudyPage>;
