import type { Metadata } from "next";
import { Suspense } from "react";
import { CompareScreen } from "@/components/screens/compare";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Comparison Studio" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Comparison Studio" />}>
      <ClientOnly fallback={<LoadingState label="Loading Comparison Studio" />}>
        <CompareScreen />
      </ClientOnly>
    </Suspense>
  );
}
