import type { MetricComparison } from "@/lib/api/schemas";

/**
 * One-row forest plot: paired-bootstrap 95% CI of (candidate − baseline) with the point estimate.
 * Each row has its own symmetric scale (metrics use different units); the numbers are also in the table.
 */
export function ForestBar({ c }: { c: MetricComparison }) {
  const span = Math.max(Math.abs(c.ci_low), Math.abs(c.ci_high), Math.abs(c.delta)) * 1.15 || 1;
  const x = (v: number) => 80 + (v / span) * 76;
  return (
    <svg viewBox="0 0 160 20" className="h-5 w-40" aria-hidden focusable="false">
      <line x1="80" y1="2" x2="80" y2="18" className="stroke-muted-foreground" strokeWidth="1" strokeDasharray="2 2" />
      <line x1={x(c.ci_low)} y1="10" x2={x(c.ci_high)} y2="10" className={c.significant ? "stroke-primary" : "stroke-muted-foreground"} strokeWidth="2" />
      <line x1={x(c.ci_low)} y1="6" x2={x(c.ci_low)} y2="14" className={c.significant ? "stroke-primary" : "stroke-muted-foreground"} strokeWidth="2" />
      <line x1={x(c.ci_high)} y1="6" x2={x(c.ci_high)} y2="14" className={c.significant ? "stroke-primary" : "stroke-muted-foreground"} strokeWidth="2" />
      <circle cx={x(c.delta)} cy="10" r="3.5" className={c.significant ? "fill-primary" : "fill-muted-foreground"} />
    </svg>
  );
}
