"use client";

import { createContext, useContext, useMemo, type ReactNode } from "react";
import { API_URL } from "@/lib/config";
import { apiKeyStore, tenantStore } from "@/lib/stores";
import { createApiClient, type ApiClient } from "./client";

const Ctx = createContext<ApiClient | null>(null);

export function ApiProvider({ client, children }: { client?: ApiClient; children: ReactNode }) {
  const value = useMemo(
    () =>
      client ??
      createApiClient({
        baseUrl: API_URL,
        getApiKey: () => apiKeyStore.get() || null,
        // X-Tenant-ID is informational (the backend derives the tenant from the key) and is NOT among the CORS-allowed
        // request headers, so it is only sent through the same-origin `/backend` proxy, never to a direct cross-origin API.
        getTenant: () => (/^https?:\/\//i.test(API_URL) ? null : tenantStore.get() || null),
      }),
    [client],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useApi(): ApiClient {
  const c = useContext(Ctx);
  if (!c) throw new Error("useApi must be used inside <ApiProvider>");
  return c;
}
