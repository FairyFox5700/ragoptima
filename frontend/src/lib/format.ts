/** Presentation helpers. They format backend values; they never invent them. */

export interface MetricMeta {
  label: string;
  /** true: higher is better; false: lower is better */
  higherIsBetter: boolean;
  kind: "ratio" | "ms" | "usd" | "count" | "number";
}

/** Direction/units for metric ids emitted by the backend (see METRIC_CATALOG / PREFERRED_DIRECTION). */
const META: Record<string, MetricMeta> = {
  "recall@k": { label: "Recall@K", higherIsBetter: true, kind: "ratio" },
  "precision@k": { label: "Precision@K", higherIsBetter: true, kind: "ratio" },
  mrr: { label: "MRR", higherIsBetter: true, kind: "ratio" },
  "ndcg@k": { label: "NDCG@K", higherIsBetter: true, kind: "ratio" },
  "hit_rate@k": { label: "Hit rate@K", higherIsBetter: true, kind: "ratio" },
  context_precision: { label: "Context precision", higherIsBetter: true, kind: "ratio" },
  context_recall: { label: "Context recall", higherIsBetter: true, kind: "ratio" },
  answer_correctness: { label: "Answer correctness", higherIsBetter: true, kind: "ratio" },
  answer_relevance: { label: "Answer relevance", higherIsBetter: true, kind: "ratio" },
  faithfulness: { label: "Faithfulness", higherIsBetter: true, kind: "ratio" },
  citation_accuracy: { label: "Citation accuracy", higherIsBetter: true, kind: "ratio" },
  abstention_accuracy: { label: "Abstention accuracy", higherIsBetter: true, kind: "ratio" },
  hallucination_rate: { label: "Hallucination rate", higherIsBetter: false, kind: "ratio" },
  error_rate: { label: "Error rate", higherIsBetter: false, kind: "ratio" },
  p50_latency_ms: { label: "P50 latency", higherIsBetter: false, kind: "ms" },
  p95_latency_ms: { label: "P95 latency", higherIsBetter: false, kind: "ms" },
  p99_latency_ms: { label: "P99 latency", higherIsBetter: false, kind: "ms" },
  avg_latency_ms: { label: "Avg latency", higherIsBetter: false, kind: "ms" },
  cost_per_query: { label: "Cost / query", higherIsBetter: false, kind: "usd" },
  cost_per_successful_answer: { label: "Cost / successful answer", higherIsBetter: false, kind: "usd" },
  total_cost: { label: "Total cost", higherIsBetter: false, kind: "usd" },
  // Per-case metric names used by the paired comparison (aggregate names above are used elsewhere).
  latency_ms: { label: "Latency (per case)", higherIsBetter: false, kind: "ms" },
  cost: { label: "Cost (per case)", higherIsBetter: false, kind: "usd" },
  input_tokens: { label: "Input tokens", higherIsBetter: false, kind: "count" },
  output_tokens: { label: "Output tokens", higherIsBetter: false, kind: "count" },
  total_tokens: { label: "Total tokens", higherIsBetter: false, kind: "count" },
  avg_input_tokens: { label: "Avg input tokens", higherIsBetter: false, kind: "count" },
  avg_output_tokens: { label: "Avg output tokens", higherIsBetter: false, kind: "count" },
  avg_total_tokens: { label: "Avg total tokens", higherIsBetter: false, kind: "count" },
};

/**
 * Regressions are reported on aggregate metric names (e.g. p95_latency_ms) while the paired comparison
 * is keyed by per-case names (latency_ms). This maps a comparison key to the regression ids that refer to it.
 */
export const REGRESSION_ALIASES: Record<string, readonly string[]> = {
  latency_ms: ["avg_latency_ms", "p50_latency_ms", "p95_latency_ms", "p99_latency_ms"],
  cost: ["cost_per_query"],
};

export function titleCase(id: string): string {
  const s = id.replace(/[_-]+/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export function metricMeta(id: string): MetricMeta {
  return META[id] ?? { label: titleCase(id), higherIsBetter: true, kind: "number" };
}

export function fmtNumber(v: number | null | undefined, digits = 3): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  if (Number.isInteger(v)) return v.toLocaleString("en-US");
  return v.toLocaleString("en-US", { maximumFractionDigits: digits });
}

export function fmtMetric(id: string, v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  switch (metricMeta(id).kind) {
    case "ms":
      return `${Math.round(v).toLocaleString("en-US")} ms`;
    case "usd":
      return `$${v.toFixed(v !== 0 && Math.abs(v) < 0.01 ? 5 : 3)}`;
    case "ratio":
      return v.toFixed(3);
    case "count":
      return fmtNumber(v, 1);
    default:
      return fmtNumber(v);
  }
}

export function fmtSigned(v: number | null | undefined, digits = 3): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const s = v.toFixed(digits);
  return v > 0 ? `+${s}` : s;
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso.endsWith("Z") || /[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

export function fmtParamValue(v: unknown): string {
  if (typeof v === "boolean") return v ? "on" : "off";
  if (typeof v === "number") return fmtNumber(v, 4);
  if (v === null || v === undefined) return "—";
  return String(v);
}

export function shortId(id: string, n = 8): string {
  return id.length > n ? id.slice(0, n) : id;
}

export function fmtDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const m = Math.floor(s / 60);
  return m > 0 ? `${m}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`;
}
