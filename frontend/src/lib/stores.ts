import { z } from "zod";
import "./zod-config";
import { createLocalStore } from "./local-store";

/* ------------------------------------------------------------------ remembered studies
 * The milestone-1 backend has no "list studies" endpoint, so the UI remembers the study ids
 * it has started or the user has opened (validated against GET /api/optimization/{id}). */
export const RememberedStudy = z.object({
  id: z.string(),
  name: z.string(),
  algorithm: z.string().optional(),
  addedAt: z.string(),
});
export type RememberedStudy = z.infer<typeof RememberedStudy>;

export const studiesStore = createLocalStore<RememberedStudy[]>({
  key: "ragoptima.studies.v1",
  schema: z.array(RememberedStudy),
  fallback: [],
});

export function rememberStudy(s: { id: string; name: string; algorithm?: string }): void {
  const cur = studiesStore.get().filter((x) => x.id !== s.id);
  studiesStore.set([{ ...s, addedAt: new Date().toISOString() }, ...cur].slice(0, 50));
}

export function forgetStudy(id: string): void {
  studiesStore.set(studiesStore.get().filter((x) => x.id !== id));
}

/* ------------------------------------------------------------------ demo mode */
export const demoStore = createLocalStore<boolean>({
  key: "ragoptima.demo.v1",
  schema: z.boolean(),
  fallback: false,
});

/* ------------------------------------------------------------------ API key (session only, never persisted) */
export const apiKeyStore = createLocalStore<string>({
  key: "ragoptima.apiKey.v1",
  schema: z.string(),
  fallback: "",
  storage: () => (typeof window === "undefined" ? undefined : window.sessionStorage),
});
