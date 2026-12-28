import type { Metadata } from "next";
import { Suspense } from "react";
import { ExplorerScreen } from "@/components/screens/explorer";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Experiment Explorer" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Experiment Explorer" />}>
      <ClientOnly fallback={<LoadingState label="Loading Experiment Explorer" />}>
        <ExplorerScreen />
      </ClientOnly>
    </Suspense>
  );
}
