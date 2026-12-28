import type { Metadata } from "next";
import { Suspense } from "react";
import { ApplicationsScreen } from "@/components/screens/applications";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Applications" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Applications" />}>
      <ClientOnly fallback={<LoadingState label="Loading Applications" />}>
        <ApplicationsScreen />
      </ClientOnly>
    </Suspense>
  );
}
