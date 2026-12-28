"use client";

import { ErrorState } from "@/components/state";

export default function GlobalError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return <ErrorState error={error} onRetry={reset} title="This screen crashed" />;
}
