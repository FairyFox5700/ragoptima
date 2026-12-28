"use client";

import type { ReactNode } from "react";
import { useMounted } from "@/lib/use-mounted";

/**
 * Screens are driven entirely by TanStack Query data that only exists in the browser. Rendering them
 * only after mount guarantees hydration never sees cache state the server HTML did not (a shared
 * query, e.g. /health, can already be resolved when a deferred Suspense boundary hydrates).
 */
export function ClientOnly({ fallback, children }: { fallback: ReactNode; children: ReactNode }) {
  const mounted = useMounted();
  return <>{mounted ? children : fallback}</>;
}
