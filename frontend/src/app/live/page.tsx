import type { Metadata } from "next";
import { Suspense } from "react";
import { LiveScreen } from "@/components/screens/live";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Live Optimization" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Live Optimization" />}>
      <ClientOnly fallback={<LoadingState label="Loading Live Optimization" />}>
        <LiveScreen />
      </ClientOnly>
    </Suspense>
  );
}
