import type { Metadata } from "next";
import { Suspense } from "react";
import { BuilderScreen } from "@/components/screens/builder";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Experiment Builder" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Experiment Builder" />}>
      <ClientOnly fallback={<LoadingState label="Loading Experiment Builder" />}>
        <BuilderScreen />
      </ClientOnly>
    </Suspense>
  );
}
