import type { Metadata } from "next";
import { Suspense } from "react";
import { DatasetsScreen } from "@/components/screens/datasets";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Dataset Studio" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Dataset Studio" />}>
      <ClientOnly fallback={<LoadingState label="Loading Dataset Studio" />}>
        <DatasetsScreen />
      </ClientOnly>
    </Suspense>
  );
}
