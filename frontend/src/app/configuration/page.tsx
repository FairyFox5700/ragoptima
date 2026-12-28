import type { Metadata } from "next";
import { Suspense } from "react";
import { ConfigurationScreen } from "@/components/screens/configuration";
import { ClientOnly } from "@/components/client-only";
import { LoadingState } from "@/components/state";

export const metadata: Metadata = { title: "Configuration Studio" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading Configuration Studio" />}>
      <ClientOnly fallback={<LoadingState label="Loading Configuration Studio" />}>
        <ConfigurationScreen />
      </ClientOnly>
    </Suspense>
  );
}
