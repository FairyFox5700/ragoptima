import type { Metadata } from "next";
import { Suspense } from "react";
import { ReportsScreen } from "@/components/screens/reports";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Reports" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Reports" />}>
      <ClientOnly fallback={<LoadingState label="Loading Reports" />}>
        <ReportsScreen />
      </ClientOnly>
    </Suspense>
  );
}
