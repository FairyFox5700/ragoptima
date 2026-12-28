import type { Study } from "@/lib/api/schemas";
import { fmtNumber } from "@/lib/format";

export type StageState = "done" | "active" | "pending" | "skipped" | "manual";

export interface Stage {
  id: "baseline" | "search" | "validation" | "holdout" | "verdict" | "export";
  label: string;
  state: StageState;
  detail: string;
}

/**
 * The backend's selection protocol (service.py): baseline -> train search -> validation shortlist ->
 * one-time holdout -> verdict -> approved export. State is derived only from the study returned by
 * GET /api/optimization/{id}.
 */
export function protocolStages(study: Study | null): Stage[] {
  const s = study?.summary ?? null;
  const running = study?.status === "running" || study?.status === "created";
  const finished = !!study && !running;
  const hasWinner = !!s?.winner_config_id;
  const cancelled = study?.status === "cancelled";

  return [
    {
      id: "baseline",
      label: "Baseline (train)",
      state: !study ? "pending" : "done",
      detail: s?.baseline_score != null ? `score ${fmtNumber(s.baseline_score, 4)}` : study ? "evaluated on the train partition" : "waiting for a study",
    },
    {
      id: "search",
      label: "Search (train)",
      state: !study ? "pending" : running ? "active" : "done",
      detail: study ? `${study.n_trials} trial${study.n_trials === 1 ? "" : "s"}${s?.stop_reason ? ` · stop: ${s.stop_reason}` : ""}` : "—",
    },
    {
      id: "validation",
      label: "Validate shortlist",
      state: !finished ? "pending" : cancelled ? "skipped" : s?.selected_on === "validation" && (hasWinner || !!s.note) ? (hasWinner ? "done" : "skipped") : "skipped",
      detail: hasWinner && s?.winner_validation_score != null ? `winner val. score ${fmtNumber(s.winner_validation_score, 4)}` : finished ? (s?.note ?? "no validated winner") : "after the search ends",
    },
    {
      id: "holdout",
      label: "Holdout (once)",
      state: !finished ? "pending" : s?.holdout_evaluation_id ? "done" : "skipped",
      detail: s?.n_holdout_cases != null ? `${s.n_holdout_cases} unseen cases` : finished ? "not evaluated" : "evaluated exactly once",
    },
    {
      id: "verdict",
      label: "Verdict",
      state: s?.verdict ? "done" : finished ? "skipped" : "pending",
      detail: s?.verdict ? s.verdict.level.replaceAll("_", " ") : finished ? "no verdict" : "after holdout",
    },
    {
      id: "export",
      label: "Approved export",
      state: hasWinner && s?.holdout_evaluation_id ? "manual" : "pending",
      detail: hasWinner ? "needs human approval; nothing is applied" : "needs a validated winner",
    },
  ];
}
