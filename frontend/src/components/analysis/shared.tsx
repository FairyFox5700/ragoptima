import { Badge } from "@/components/ui/badge";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import type { ConfigDiff, Metrics, Verdict, VerdictLevel } from "@/lib/api/schemas";
import { fmtMetric, fmtParamValue, metricMeta } from "@/lib/format";
import { cn } from "@/lib/utils";

const VERDICT: Record<VerdictLevel, { label: string; variant: "success" | "warning" | "destructive" | "neutral"; action: string }> = {
  confirmed: { label: "Confirmed", variant: "success", action: "Eligible for human approval" },
  directional: { label: "Directional only", variant: "warning", action: "Treat as a lead, not as proof" },
  improved_with_regressions: { label: "Improved, with regressions", variant: "warning", action: "Review the trade-offs before any deployment" },
  not_confirmed: { label: "Not confirmed", variant: "destructive", action: "Do not deploy on this evidence" },
};

export function verdictInfo(level: VerdictLevel) {
  return VERDICT[level];
}

export function VerdictBadge({ verdict }: { verdict: Verdict }) {
  const v = VERDICT[verdict.level];
  return <Badge variant={v.variant}>{v.label}</Badge>;
}

export function ConfigDiffTable({ diff, label = "Configuration changes" }: { diff: ConfigDiff; label?: string }) {
  const rows = Object.entries(diff);
  if (rows.length === 0) return <p className="text-sm text-muted-foreground">The two configurations are identical.</p>;
  return (
    <TableWrap label={label}>
      <Table>
        <thead>
          <tr>
            <Th>Parameter</Th>
            <Th>Baseline</Th>
            <Th>Candidate</Th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([k, v]) => (
            <tr key={k}>
              <Td className="font-mono text-xs">{k}</Td>
              <Td>{fmtParamValue(v.baseline)}</Td>
              <Td className="font-semibold">{fmtParamValue(v.candidate)}</Td>
            </tr>
          ))}
        </tbody>
      </Table>
    </TableWrap>
  );
}

/** Metric ids shown first in dense tables; everything else follows alphabetically. */
export const HEADLINE_METRICS = ["answer_correctness", "faithfulness", "hallucination_rate", "recall@k", "mrr", "context_precision", "p95_latency_ms", "cost_per_query"] as const;

export function MetricsTable({ metrics, label, only, sampleSizes }: { metrics: Metrics; label: string; only?: readonly string[]; sampleSizes?: Record<string, number> }) {
  const ids = (only ?? Object.keys(metrics)).filter((k) => k in metrics);
  return (
    <TableWrap label={label}>
      <Table>
        <thead>
          <tr>
            <Th>Metric</Th>
            <Th className="text-right">Value</Th>
            {sampleSizes ? <Th className="text-right">n</Th> : null}
          </tr>
        </thead>
        <tbody>
          {ids.map((k) => (
            <tr key={k}>
              <Td>
                {metricMeta(k).label}
                {metricMeta(k).kind !== "number" ? <span className="ml-1.5 text-xs text-muted-foreground">{metricMeta(k).higherIsBetter ? "↑ higher is better" : "↓ lower is better"}</span> : null}
              </Td>
              <Td className="text-right font-semibold">{fmtMetric(k, metrics[k])}</Td>
              {sampleSizes ? <Td className="text-right text-muted-foreground">{sampleSizes[k] ?? "—"}</Td> : null}
            </tr>
          ))}
        </tbody>
      </Table>
    </TableWrap>
  );
}

export function DeltaText({ metric, delta }: { metric: string; delta: number }) {
  const better = metricMeta(metric).higherIsBetter ? delta > 0 : delta < 0;
  const neutral = Math.abs(delta) < 1e-12;
  return (
    <span className={cn("font-semibold", neutral ? "text-muted-foreground" : better ? "text-success-foreground" : "text-destructive")}>
      {neutral ? "±0" : `${delta > 0 ? "+" : "−"}${fmtMetric(metric, Math.abs(delta))}`}
      <span className="sr-only">{neutral ? " no change" : better ? " (improvement)" : " (worse)"}</span>
    </span>
  );
}
