"use client";

import { Download, Printer } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { AnalyticsReportPanel } from "@/components/analysis/backend-analytics";
import { ConfigDiffTable, MetricsTable, VerdictBadge } from "@/components/analysis/shared";
import { ProtocolFlow } from "@/components/study/protocol-flow";
import { StudyScope } from "@/components/study/study-scope";
import { Callout, ErrorState, LoadingState, NotSupported, Stat } from "@/components/state";
import { useReport } from "@/lib/api/hooks";
import type { Report, Study } from "@/lib/api/schemas";
import { downloadText } from "@/lib/download";
import { fmtMetric, fmtNumber, metricMeta } from "@/lib/format";
import { protocolStages } from "@/lib/protocol";

const HOLDOUT_ROWS = ["answer_correctness", "faithfulness", "hallucination_rate", "recall@k", "mrr", "context_precision", "p95_latency_ms", "cost_per_query"];

function Body({ study }: { study: Study }) {
  const q = useReport(study.id);
  if (q.isPending) return <LoadingState label="Loading report" />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const r: Report = q.data;
  const budget = Object.entries(r.budget).filter(([, v]) => v !== null && v !== 0).map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`);

  return (
    <div className="grid gap-6" data-testid="report">
      <div className="flex flex-wrap gap-2 print:hidden">
        <Button variant="outline" onClick={() => window.print()}>
          <Printer aria-hidden /> Print / save as PDF
        </Button>
        <Button variant="outline" onClick={() => downloadText(`report-${r.study_id}.json`, JSON.stringify(r, null, 2), "application/json")}>
          <Download aria-hidden /> Download JSON
        </Button>
        <NotSupported id="rep-pdf" label="Server-rendered PDF / scheduled reports" reason="The backend only serves the report as JSON. Use the browser's print dialog for PDF." />
      </div>

      {r.simulated ? <Callout tone="warning">{r.notice}</Callout> : null}

      <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Status" value={r.status} hint={r.stop_reason ? `stopped: ${r.stop_reason}` : undefined} />
        <Stat label="Algorithm" value={r.algorithm} hint={r.strategy ?? undefined} />
        <Stat label="Trials" value={r.n_trials ?? "—"} hint={budget.join(" · ") || undefined} />
        <Stat label="Search cost" value={r.total_search_cost === null ? "—" : `$${r.total_search_cost.toFixed(3)}`} hint="simulated" />
      </dl>

      <Card>
        <CardHeader>
          <CardTitle>Verdict</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {r.verdict ? (
            <>
              <div>
                <VerdictBadge verdict={r.verdict} />
              </div>
              <p className="text-sm">{r.verdict.text}</p>
            </>
          ) : (
            <p className="text-sm text-muted-foreground">No verdict: the study produced no validated winner.</p>
          )}
        </CardContent>
      </Card>

      <section aria-labelledby="rep-proto">
        <h2 id="rep-proto" className="mb-2 text-base font-semibold">
          Protocol
        </h2>
        <ProtocolFlow stages={protocolStages(study)} />
      </section>

      <Card>
        <CardHeader>
          <CardTitle>Objective</CardTitle>
          <CardDescription>{r.strategy_explanation}</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <TableWrap label="Objectives">
            <Table>
              <thead>
                <tr>
                  <Th>Metric</Th>
                  <Th>Direction</Th>
                  <Th className="text-right">Bounds</Th>
                  <Th className="text-right">Weight</Th>
                </tr>
              </thead>
              <tbody>
                {r.objectives.objectives.map((o) => (
                  <tr key={o.metric}>
                    <Td>{metricMeta(o.metric).label}</Td>
                    <Td>{o.direction}</Td>
                    <Td className="text-right">
                      {fmtNumber(o.lower)} – {fmtNumber(o.upper)}
                    </Td>
                    <Td className="text-right">{fmtNumber(o.weight)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </TableWrap>
          {r.objectives.constraints.length > 0 ? (
            <ul className="flex flex-wrap gap-1.5">
              {r.objectives.constraints.map((c, i) => (
                <li key={i}>
                  <Badge variant="outline">
                    constraint: {c.metric} {c.op} {c.threshold}
                  </Badge>
                </li>
              ))}
            </ul>
          ) : null}
        </CardContent>
      </Card>

      {r.holdout ? (
        <Card>
          <CardHeader>
            <CardTitle>Holdout results</CardTitle>
            <CardDescription>The only unbiased numbers in this report: one evaluation of each configuration on unseen cases.</CardDescription>
          </CardHeader>
          <CardContent>
            <TableWrap label="Holdout baseline vs winner">
              <Table>
                <thead>
                  <tr>
                    <Th>Metric</Th>
                    <Th className="text-right">Baseline</Th>
                    <Th className="text-right">Winner</Th>
                  </tr>
                </thead>
                <tbody>
                  {HOLDOUT_ROWS.filter((m) => m in r.holdout!.baseline).map((m) => (
                    <tr key={m}>
                      <Td>{metricMeta(m).label}</Td>
                      <Td className="text-right">{fmtMetric(m, r.holdout!.baseline[m])}</Td>
                      <Td className="text-right font-semibold">{fmtMetric(m, r.holdout!.winner[m])}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </TableWrap>
          </CardContent>
        </Card>
      ) : null}

      {r.config_diff ? (
        <Card>
          <CardHeader>
            <CardTitle>Configuration changes</CardTitle>
          </CardHeader>
          <CardContent>
            <ConfigDiffTable diff={r.config_diff} />
          </CardContent>
        </Card>
      ) : null}

      {r.baseline ? (
        <Card>
          <CardHeader>
            <CardTitle>Baseline on train</CardTitle>
          </CardHeader>
          <CardContent>
            <MetricsTable metrics={r.baseline} only={HOLDOUT_ROWS} label="Baseline train metrics" />
          </CardContent>
        </Card>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle>Limitations</CardTitle>
          <CardDescription>Stated by the backend; read before acting on any number above.</CardDescription>
        </CardHeader>
        <CardContent>
          <ul className="list-disc space-y-1.5 pl-5 text-sm">
            {r.limitations.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </CardContent>
      </Card>

      <AnalyticsReportPanel studyId={study.id} />
    </div>
  );
}

export function ReportsScreen() {
  return (
    <StudyScope title="Reports" description="The full, citable record of a study: objective, protocol, holdout evidence and limitations." pollWhileRunning>
      {(study) => <Body study={study} />}
    </StudyScope>
  );
}
