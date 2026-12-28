import type { DatasetFormat } from "@/lib/api/schemas-catalog";

/** Comma/semicolon separated tags → trimmed, de-duplicated list (the backend allows ≤ 50). */
export function parseTags(raw: string): string[] {
  return [...new Set(raw.split(/[,;]/).map((t) => t.trim()).filter(Boolean))].slice(0, 50);
}

/** `cases.csv` → csv, `x.jsonl`/`x.ndjson` → jsonl, `x.json` → json; anything else → null. */
export function formatFromFilename(name: string): DatasetFormat | null {
  const ext = name.toLowerCase().split(".").pop() ?? "";
  if (ext === "csv") return "csv";
  if (ext === "jsonl" || ext === "ndjson") return "jsonl";
  if (ext === "json") return "json";
  return null;
}

export const MAX_IMPORT_BYTES = 10 * 1024 * 1024;

/** UTF-8 size of the text the user pasted/chose; the backend refuses > 10 MiB. */
export function byteLength(text: string): number {
  return new TextEncoder().encode(text).length;
}

/** First rows of an import, for a "what will be sent" preview (never leaves the browser). */
export function previewRows(content: string, format: DatasetFormat, max = 3): string[] {
  if (format === "json") {
    try {
      const v: unknown = JSON.parse(content);
      const rows = Array.isArray(v) ? v : [v];
      return rows.slice(0, max).map((r) => JSON.stringify(r).slice(0, 160));
    } catch {
      return [];
    }
  }
  return content.split(/\r?\n/).filter((l) => l.trim() !== "").slice(0, max + (format === "csv" ? 1 : 0)).map((l) => l.slice(0, 160));
}

export type CasesParse = { ok: true; cases: Record<string, unknown>[] } | { ok: false; error: string };

/** Parses a JSON array of case objects for POST /api/datasets. */
export function parseCasesJson(text: string): CasesParse {
  let v: unknown;
  try {
    v = JSON.parse(text);
  } catch (e) {
    return { ok: false, error: `Not valid JSON: ${e instanceof Error ? e.message : String(e)}` };
  }
  if (!Array.isArray(v) || v.length === 0) return { ok: false, error: "Expected a non-empty JSON array of case objects." };
  if (!v.every((c) => typeof c === "object" && c !== null && !Array.isArray(c))) return { ok: false, error: "Every case must be a JSON object." };
  const bad = (v as Record<string, unknown>[]).findIndex((c) => typeof c["question"] !== "string" || c["question"].trim() === "");
  if (bad >= 0) return { ok: false, error: `Case ${bad + 1} has no "question" text.` };
  return { ok: true, cases: v as Record<string, unknown>[] };
}
