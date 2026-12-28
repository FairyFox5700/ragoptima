"use client";

import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { ChartFrame, CHART_COLORS } from "@/components/charts/chart-frame";
import { ForestBar } from "@/components/charts/forest-bar";
import { ConfigDiffTable, DeltaText } from "@/components/analysis/shared";
import { PairedComparisonPanel } from "@/components/analysis/backend-analytics";
import { StudyScope } from "@/components/study/study-scope";
import { Callout, EmptyState, ErrorState, LoadingState } from "@/components/state";
import { useComparison } from "@/lib/api/hooks";
import type { Comparison, Study } from "@/lib/api/schemas";
import { fmtMetric, metricMeta, REGRESSION_ALIASES } from "@/lib/format";

function Body({ c, study }: { c: Comparison; study: Study }) {
  const [onlySig, setOnlySig] = useState(false);
  const all = Object.values(c.metrics);
  const rows = onlySig ? all.filter((m) => m.significant) : all;
  const ratio = all.filter((m) => metricMeta(m.metric).kind === "ratio");
  const regs = new Set(c.regressions.regressions.flatMap((r) => [r.metric, ...Object.entries(REGRESSION_ALIASES).filter(([, ids]) => ids.includes(r.metric)).map(([k]) => k)]));

  return (
    <div className="grid gap-6">
      <Callout title={`Holdout comparison · ${c.n_cases} unseen cases`}>
        Baseline vs the validation-selected winner, each evaluated once on the holdout partition. Deltas are candidate − baseline; intervals are paired-bootstrap 95% CIs that treat cases as independent. A metric is “significant” only if its CI excludes zero and ≥ 20 pairs exist. Means here use only the cases where the metric exists for both runs, so they can differ slightly from the aggregate holdout means in the report.
      </Callout>

      <Card>
        <CardHeader>
          <CardTitle>What changed</CardTitle>
          <CardDescription>Configuration differences, baseline → candidate.</CardDescription>
        </CardHeader>
        <CardContent>
          <ConfigDiffTable diff={c.config_diff} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Regression check</CardTitle>
          <CardDescription>{c.regressions.summary}</CardDescription>
        </CardHeader>
        <CardContent>
          {c.regressions.insufficient_data ? <Callout tone="warning">Too few samples for regression detection.</Callout> : null}
          {c.regressions.regressions.length === 0 && !c.regressions.insufficient_data ? <Callout tone="success">No regressions against the configured thresholds.</Callout> : null}
          {c.regressions.regressions.length > 0 ? (
            <ul className="flex flex-col gap-2">
              {c.regressions.regressions.map((r) => (
                <li key={r.metric} className="rounded-lg border border-destructive/40 p-3 text-sm">
                  <strong>{metricMeta(r.metric).label}</strong>: {fmtMetric(r.metric, r.baseline)} → {fmtMetric(r.metric, r.candidate)} — {r.reason}
                </li>
              ))}
            </ul>
          ) : null}
        </CardContent>
      </Card>

      <ChartFrame
        title="Ratio metrics: baseline vs candidate"
        description="Metrics on a 0–1 scale, holdout partition. Latency and cost are in the table below."
        summary={`Baseline and candidate values for ${ratio.length} ratio metrics on the holdout set.`}
        rows={ratio}
        isEmpty={ratio.length === 0}
        columns={[
          { header: "Metric", cell: (r) => metricMeta(r.metric).label },
          { header: "Baseline", cell: (r) => fmtMetric(r.metric, r.baseline) },
          { header: "Candidate", cell: (r) => fmtMetric(r.metric, r.candidate) },
        ]}
      >
        <div className="h-80 w-full">
          <ResponsiveContainer width="100%" height="100%" minWidth={0}>
            <BarChart data={ratio.map((m) => ({ name: metricMeta(m.metric).label, Baseline: m.baseline, Candidate: m.candidate }))} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
              <CartesianGrid stroke={CHART_COLORS.grid} strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="name" stroke={CHART_COLORS.axis} tick={{ fontSize: 11 }} interval={0} angle={-40} textAnchor="end" height={64} />
              <YAxis domain={[0, 1]} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} width={36} />
              <Tooltip formatter={(v) => Number(v).toFixed(3)} />
              <Legend verticalAlign="top" height={28} />
              <Bar dataKey="Baseline" fill={CHART_COLORS.muted} isAnimationActive={false} />
              <Bar dataKey="Candidate" fill={CHART_COLORS.primary} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </ChartFrame>

      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle>All metrics</CardTitle>
            <label className="flex min-h-11 items-center gap-2 text-sm">
              <input type="checkbox" className="size-5 accent-[var(--primary)]" checked={onlySig} onChange={(e) => setOnlySig(e.target.checked)} />
              Only statistically significant
            </label>
          </div>
        </CardHeader>
        <CardContent>
          {rows.length === 0 ? (
            <EmptyState title="No significant metric" description="No metric's 95% CI excludes zero on this holdout set." />
          ) : (
            <TableWrap label="Holdout metric comparison">
              <Table>
                <thead>
                  <tr>
                    <Th>Metric</Th>
                    <Th className="text-right">Baseline</Th>
                    <Th className="text-right">Candidate</Th>
                    <Th className="text-right">Δ</Th>
                    <Th>95% CI of Δ</Th>
                    <Th>Interval</Th>
                    <Th className="text-right">Pairs</Th>
                    <Th>Result</Th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((m) => (
                    <tr key={m.metric}>
                      <Td>{metricMeta(m.metric).label}</Td>
                      <Td className="text-right">{fmtMetric(m.metric, m.baseline)}</Td>
                      <Td className="text-right font-semibold">{fmtMetric(m.metric, m.candidate)}</Td>
                      <Td className="text-right">
                        <DeltaText metric={m.metric} delta={m.delta} />
                      </Td>
                      <Td className="whitespace-nowrap text-xs">
                        [{fmtMetric(m.metric, m.ci_low)}, {fmtMetric(m.metric, m.ci_high)}]
                      </Td>
                      <Td>
                        <ForestBar c={m} />
                      </Td>
                      <Td className="text-right">{m.n_pairs}</Td>
                      <Td>
                        {m.significant ? <Badge variant="primary">significant</Badge> : <Badge>not significant</Badge>}
                        {regs.has(m.metric) ? <Badge variant="destructive" className="ml-1">regression</Badge> : null}
                        {m.note ? <span className="mt-1 block text-xs text-muted-foreground">{m.note}</span> : null}
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </TableWrap>
          )}
        </CardContent>
      </Card>
      {study.summary?.verdict ? <Callout title={`Backend verdict: ${study.summary.verdict.level.replaceAll("_", " ")}`}>{study.summary.verdict.text}</Callout> : null}
    </div>
  );
}

function Loader({ study }: { study: Study }) {
  const q = useComparison(study.id);
  if (q.isPending) return <LoadingState label="Loading holdout comparison" />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  if (q.data === null) {
    return (
      <EmptyState
        title="No holdout comparison for this study"
        description={study.status === "completed" ? "The study finished without a validated winner (no candidate satisfied the constraints on the validation set), so nothing was evaluated on the holdout partition." : `The study is ${study.status}; the holdout is evaluated once, after the search ends.`}
      />
    );
  }
  return <Body c={q.data} study={study} />;
}

export function CompareScreen() {
  return (
    <StudyScope title="Comparison Studio" description="Baseline vs optimized configuration on the untouched holdout set, with confidence intervals and regression checks." pollWhileRunning>
      {(study) => (
        <div className="grid gap-6">
          <Loader study={study} />
          <PairedComparisonPanel studyId={study.id} />
        </div>
      )}
    </StudyScope>
  );
}
