import type { HTMLAttributes, TdHTMLAttributes, ThHTMLAttributes } from "react";
import { cn } from "@/lib/utils";

/** The scroll container is focusable so keyboard users can scroll wide tables (WCAG 2.1.1). */
export function TableWrap({ className, label, ...p }: HTMLAttributes<HTMLDivElement> & { label: string }) {
  return <div role="region" aria-label={label} tabIndex={0} className={cn("relative w-full max-w-full overflow-x-auto rounded-lg border bg-card", className)} {...p} />;
}
export function Table({ className, ...p }: HTMLAttributes<HTMLTableElement>) {
  return <table className={cn("w-full border-collapse text-sm tabular", className)} {...p} />;
}
export function Th({ className, ...p }: ThHTMLAttributes<HTMLTableCellElement>) {
  return <th scope="col" className={cn("whitespace-nowrap border-b bg-muted px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-muted-foreground", className)} {...p} />;
}
export function Td({ className, ...p }: TdHTMLAttributes<HTMLTableCellElement>) {
  // Right-aligned cells hold numbers: never break them mid-value.
  return <td className={cn("border-b px-3 py-2 align-middle", className?.includes("text-right") && "whitespace-nowrap", className)} {...p} />;
}
