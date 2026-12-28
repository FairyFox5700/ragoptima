"use client";

import dynamic from "next/dynamic";
import { StageBadge } from "./stage-badge";
import { LoadingState } from "@/components/state";
import type { Stage } from "@/lib/protocol";

const Flow = dynamic(() => import("./protocol-flow-canvas"), {
  ssr: false,
  loading: () => <LoadingState label="Loading diagram" rows={1} />,
});

/**
 * Selection-protocol diagram. React Flow canvas on ≥md screens; an equivalent ordered list is
 * always in the DOM for small screens and assistive technology.
 */
export function ProtocolFlow({ stages }: { stages: Stage[] }) {
  return (
    <div>
      <ol aria-label="Optimization protocol" className="flex flex-col gap-2 md:sr-only">
        {stages.map((s, i) => (
          <li key={s.id} className="flex min-h-11 items-center justify-between gap-3 rounded-lg border bg-card px-3 py-2">
            <span className="min-w-0">
              <span className="block text-sm font-semibold">
                {i + 1}. {s.label}
              </span>
              <span className="block text-xs text-muted-foreground">{s.detail}</span>
            </span>
            <StageBadge state={s.state} />
          </li>
        ))}
      </ol>
      <div className="hidden h-[270px] w-full rounded-lg border bg-card md:block" inert>
        <Flow stages={stages} />
      </div>
    </div>
  );
}
