import type { Metadata } from "next";
import { Suspense } from "react";
import { OverviewScreen } from "@/components/screens/overview";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Overview" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Overview" />}>
      <ClientOnly fallback={<LoadingState label="Loading Overview" />}>
        <OverviewScreen />
      </ClientOnly>
    </Suspense>
  );
}
