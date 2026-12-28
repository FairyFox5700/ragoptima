import type { Metadata, Viewport } from "next";
import { headers } from "next/headers";
import type { ReactNode } from "react";
import { CspNonce } from "@/components/csp-nonce";
import { AppShell } from "@/components/layout/app-shell";
import { Providers } from "@/components/providers";
import "./globals.css";

// Every response gets a per-request CSP nonce from src/proxy.ts, so pages must render dynamically.
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: { default: "RAGOptima", template: "%s · RAGOptima" },
  description: "Autonomous RAG optimization, evaluation and experimentation platform.",
};

export const viewport: Viewport = { width: "device-width", initialScale: 1 };

export default async function RootLayout({ children }: { children: ReactNode }) {
  const nonce = (await headers()).get("x-nonce") ?? undefined;
  return (
    <html lang="en">
      <body>
        <CspNonce nonce={nonce} />
        <Providers>
          <AppShell>{children}</AppShell>
        </Providers>
      </body>
    </html>
  );
}
