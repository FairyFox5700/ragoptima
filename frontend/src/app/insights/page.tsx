import type { Metadata } from "next";
import { Suspense } from "react";
import { InsightsScreen } from "@/components/screens/insights";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Parameter Insights" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Parameter Insights" />}>
      <ClientOnly fallback={<LoadingState label="Loading Parameter Insights" />}>
        <InsightsScreen />
      </ClientOnly>
    </Suspense>
  );
}
