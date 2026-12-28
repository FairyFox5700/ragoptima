import { z } from "zod";
import "./zod-config";
import { createLocalStore } from "./local-store";

const session = () => (typeof window === "undefined" ? undefined : window.sessionStorage);

/* ------------------------------------------------------------------ API key + tenant label (session only)
 * Secrets never outlive the tab: the key and the tenant label live in sessionStorage and nowhere else
 * (not localStorage, not the query cache keys, not the build). */
export const apiKeyStore = createLocalStore<string>({
  key: "ragoptima.apiKey.v1",
  schema: z.string(),
  fallback: "",
  storage: session,
});

/**
 * Optional tenant label. The backend derives the tenant from the API key and ignores any tenant header
 * for authorisation (docs/API.md, "Tenancy"); the label is sent as `X-Tenant-ID` for gateways / log
 * correlation, shown in the top bar, and scopes this browser's remembered-study list so two tenants
 * sharing a browser never see each other's ids.
 */
export const tenantStore = createLocalStore<string>({
  key: "ragoptima.tenant.v1",
  schema: z.string(),
  fallback: "",
  storage: session,
});

/** `rgo_<8 hex>_<secret>`: the 8-hex prefix is the public key id (stored for support, not secret). */
export function keyId(key: string): string {
  const m = /^rgo_([0-9a-f]{8})_/.exec(key);
  return m ? m[1]! : key ? "key" : "";
}

/** Storage scope of per-tenant browser data. Never contains the secret part of the key. */
export function sessionScope(): string {
  const tenant = tenantStore.get().trim().toLowerCase().replace(/[^a-z0-9_.-]/g, "-").slice(0, 64);
  const kid = keyId(apiKeyStore.get());
  return [tenant || "default", kid].filter(Boolean).join(":");
}

/** Sets key + tenant together and re-scopes everything that depends on them. */
export function setCredentials(key: string, tenant: string): void {
  apiKeyStore.set(key.trim());
  tenantStore.set(tenant.trim());
  studiesStore.refresh();
}

/* ------------------------------------------------------------------ remembered studies
 * Fallback for backends without `GET /api/studies`: the UI remembers the study ids it has started or
 * the user has opened (validated against GET /api/optimization/{id}), per tenant/key scope. */
export const RememberedStudy = z.object({
  id: z.string(),
  name: z.string(),
  algorithm: z.string().optional(),
  addedAt: z.string(),
});
export type RememberedStudy = z.infer<typeof RememberedStudy>;

export const studiesStore = createLocalStore<RememberedStudy[]>({
  key: () => {
    const scope = sessionScope();
    return scope === "default" ? "ragoptima.studies.v1" : `ragoptima.studies.v1:${scope}`;
  },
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
