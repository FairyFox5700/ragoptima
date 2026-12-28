import type { ConfigValues } from "@/lib/api/schemas";
import type { ApplicationRecord } from "@/lib/api/schemas-catalog";
import { fmtDate } from "@/lib/format";

/** Outcome of the most recent connection test of an application, as a badge. */
export function lastTest(app: Pick<ApplicationRecord, "last_test" | "last_test_at">): { label: string; variant: "success" | "destructive" | "neutral" } {
  if (!app.last_test_at) return { label: "never tested", variant: "neutral" };
  const ok = typeof app.last_test === "object" && app.last_test !== null && (app.last_test as { ok?: unknown }).ok === true;
  return { label: `${ok ? "last test ok" : "last test failed"} · ${fmtDate(app.last_test_at)}`, variant: ok ? "success" : "destructive" };
}

/**
 * Starter definition for a black-box HTTP application (docs/CONNECTORS.md). Credentials are `env:NAME`
 * references only: the backend refuses inline secrets, and this UI never asks for one.
 */
export const BLACKBOX_TEMPLATE = {
  base_url: "https://rag.example.com/api",
  request: { method: "POST", path: "/v1/query", question_path: "input.question", body_template: { options: { stream: false } } },
  response: {
    answer_path: "data.answer",
    documents_path: "data.sources",
    document: { id_path: "doc", chunk_id_path: "chunk", text_path: "content", score_path: "sim" },
    citations_path: "data.citations",
    latency_ms_path: "meta.latency_ms",
  },
  auth: { type: "bearer", secret_ref: "env:RAG_API_KEY" },
  parameters: {
    top_k: { target: "body", path: "options.k" },
    retrieval_strategy: { target: "body", path: "options.mode", value_map: { dense: "vector", sparse: "keyword", hybrid: "mix", multi_query: "mq" } },
    chunk_size: { target: "header", path: "X-Chunk-Size", mode: "reindex" },
  },
  health: { path: "/health" },
  simulated: false,
};

export function templateFor(type: string, factories: readonly string[]): Record<string, unknown> {
  if (type === "blackbox_http") return BLACKBOX_TEMPLATE;
  return { kind: type, factory: factories[0] ?? "my-registered-factory" };
}

export type SpecParse = { ok: true; spec: Record<string, unknown> } | { ok: false; error: string };

export function parseSpecJson(text: string): SpecParse {
  let v: unknown;
  try {
    v = JSON.parse(text);
  } catch (e) {
    return { ok: false, error: `The definition is not valid JSON: ${e instanceof Error ? e.message : String(e)}` };
  }
  if (typeof v !== "object" || v === null || Array.isArray(v)) return { ok: false, error: "The definition must be a JSON object." };
  return { ok: true, spec: v as Record<string, unknown> };
}

/** Rough client-side guard so an inline credential is caught before it leaves the browser. */
export function inlineSecretPaths(spec: unknown, path = ""): string[] {
  if (typeof spec !== "object" || spec === null) return [];
  const out: string[] = [];
  for (const [k, v] of Object.entries(spec as Record<string, unknown>)) {
    const p = path ? `${path}.${k}` : k;
    if (/^(secret|password|token|api_?key|authorization)$/i.test(k) && typeof v === "string" && v !== "") out.push(p);
    else out.push(...inlineSecretPaths(v, p));
  }
  return out;
}

export function parseConfigJson(text: string): { ok: true; values: ConfigValues } | { ok: false; error: string } {
  if (text.trim() === "") return { ok: true, values: {} };
  try {
    const v: unknown = JSON.parse(text);
    if (typeof v !== "object" || v === null || Array.isArray(v)) return { ok: false, error: "Configuration must be a JSON object." };
    for (const [k, x] of Object.entries(v)) if (!["string", "number", "boolean"].includes(typeof x)) return { ok: false, error: `Value of “${k}” must be a string, number or boolean.` };
    return { ok: true, values: v as ConfigValues };
  } catch (e) {
    return { ok: false, error: `Not valid JSON: ${e instanceof Error ? e.message : String(e)}` };
  }
}
