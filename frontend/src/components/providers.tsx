"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { ApiProvider } from "@/lib/api/context";
import type { ApiClient } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import { RunProvider } from "@/lib/api/run-context";

export function makeQueryClient(opts: { retry?: boolean } = {}): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        refetchOnWindowFocus: false,
        retry: (failureCount, error) => {
          if (opts.retry === false) return false;
          if (isApiError(error) && (error.kind === "http" || error.kind === "contract")) return false;
          return failureCount < 2;
        },
        retryDelay: (n) => Math.min(1000 * 2 ** n, 4000),
      },
      mutations: { retry: false },
    },
  });
}

export function Providers({ children, client, queryClient }: { children: ReactNode; client?: ApiClient; queryClient?: QueryClient }) {
  const [qc] = useState(() => queryClient ?? makeQueryClient());
  return (
    <QueryClientProvider client={qc}>
      <ApiProvider client={client}>
        <RunProvider>{children}</RunProvider>
      </ApiProvider>
    </QueryClientProvider>
  );
}
