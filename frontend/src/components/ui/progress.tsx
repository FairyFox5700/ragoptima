import { cn } from "@/lib/utils";

/** SVG-based so no inline `style` attribute is needed (CSP `style-src` stays strict). */
export function Progress({ value, max = 100, label, className }: { value: number; max?: number; label: string; className?: string }) {
  const pct = Math.max(0, Math.min(100, max > 0 ? (value / max) * 100 : 0));
  return (
    <div role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={Math.min(value, max)} className={cn("h-2.5 w-full overflow-hidden rounded-full bg-muted", className)}>
      <svg className="h-full w-full" preserveAspectRatio="none" viewBox="0 0 100 10" aria-hidden>
        <rect x="0" y="0" width={pct} height="10" className="fill-primary" />
      </svg>
    </div>
  );
}
