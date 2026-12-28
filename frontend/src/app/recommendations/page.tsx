import type { Metadata } from "next";
import { Suspense } from "react";
import { RecommendationsScreen } from "@/components/screens/recommendations";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Recommendations" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Recommendations" />}>
      <ClientOnly fallback={<LoadingState label="Loading Recommendations" />}>
        <RecommendationsScreen />
      </ClientOnly>
    </Suspense>
  );
}
