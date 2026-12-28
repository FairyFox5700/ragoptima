"use client";

import { Download } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/form";
import { ConfigDiffTable, VerdictBadge, verdictInfo } from "@/components/analysis/shared";
import { StudyScope } from "@/components/study/study-scope";
import { Callout, EmptyState, ErrorState, LoadingState, NotSupported } from "@/components/state";
import { useExportConfig, useReport } from "@/lib/api/hooks";
import { ExportRequest, type Report, type Study } from "@/lib/api/schemas";
import { downloadText } from "@/lib/download";
import { fmtMetric, fmtSigned, metricMeta } from "@/lib/format";

function ExportPanel({ study, report }: { study: Study; report: Report }) {
  const exp = useExportConfig(study.id);
  const [approvedBy, setApprovedBy] = useState("");
  const [format, setFormat] = useState<"yaml" | "json">("yaml");
  const [formError, setFormError] = useState<string | null>(null);

  function submit(e: FormEvent) {
    e.preventDefault();
    const parsed = ExportRequest.safeParse({ format, approved_by: approvedBy });
    if (!parsed.success) {
      setFormError(parsed.error.issues[0]?.message ?? "Invalid input");
      return;
    }
    setFormError(null);
    exp.mutate(parsed.data);
  }

  const regressions = report.regressions?.regressions ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Approve and export</CardTitle>
        <CardDescription>Export is gated by the backend: it needs a holdout evaluation and a named human approver, and it applies nothing anywhere.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {regressions.length > 0 ? (
          <Callout tone="warning" title="This configuration has holdout regressions">
            Exporting does not hide them: {regressions.map((r) => metricMeta(r.metric).label).join(", ")}.
          </Callout>
        ) : null}
        <form onSubmit={submit} noValidate className="grid gap-3 sm:grid-cols-[1fr_10rem_auto] sm:items-end">
          <Field id="exp-by" label="Approved by" hint="Your name; recorded with the export." error={formError}>
            {(a) => <Input {...a} value={approvedBy} onChange={(e) => setApprovedBy(e.target.value)} autoComplete="name" />}
          </Field>
          <Field id="exp-fmt" label="Format">
            {(a) => (
              <Select {...a} value={format} onChange={(e) => setFormat(e.target.value as "yaml" | "json")}>
                <option value="yaml">YAML</option>
                <option value="json">JSON</option>
              </Select>
            )}
          </Field>
          <Button type="submit" disabled={exp.isPending}>
            {exp.isPending ? "Exporting…" : "Approve & export"}
          </Button>
        </form>
        {exp.isError ? <ErrorState error={exp.error} /> : null}
        {exp.data ? (
          <div className="flex flex-col gap-2" aria-live="polite">
            <Callout tone="success" title={`Exported by ${exp.data.approved_by}`}>
              {exp.data.notice}
            </Callout>
            <pre className="max-h-80 overflow-auto rounded-lg border bg-muted p-3 font-mono text-xs" tabIndex={0} aria-label="Exported configuration">
              {exp.data.content}
            </pre>
            <div>
              <Button variant="outline" onClick={() => downloadText(`config-${exp.data.config_id}.${exp.data.format}`, exp.data.content, exp.data.format === "json" ? "application/json" : "text/yaml")}>
                <Download aria-hidden /> Download {exp.data.format.toUpperCase()}
              </Button>
            </div>
          </div>
        ) : null}
        <NotSupported id="apply-prod" label="Apply to production" reason="By design the backend never applies a configuration to a live system. Applying the exported file is a manual, separately approved step." />
      </CardContent>
    </Card>
  );
}

function Body({ study }: { study: Study }) {
  const q = useReport(study.id);
  if (q.isPending) return <LoadingState label="Loading report" />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const r = q.data;

  if (!r.winner || !r.verdict) {
    return (
      <div className="grid gap-4">
        <EmptyState
          title="No recommendation: no validated winner"
          description={study.status === "completed" ? "No candidate satisfied the constraints on the validation set, so the backend selected no configuration and ran no holdout evaluation." : `The study is ${study.status}. A recommendation is produced after validation and the single holdout evaluation.`}
        />
        <NotSupported id="rec-engine" label="Ranked next-experiment suggestions" reason="The backend serves grounded recommendations at GET /api/optimization/{id}/recommendations (see docs/ANALYTICS.md), but this screen is not wired to them yet; only the evidence-based verdict of a finished study is shown." />
      </div>
    );
  }
  const v = verdictInfo(r.verdict.level);
  const improvements = r.regressions?.improvements ?? [];
  const regs = r.regressions?.regressions ?? [];
  return (
    <div className="grid gap-6">
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center gap-2">
            <CardTitle>Verdict</CardTitle>
            <VerdictBadge verdict={r.verdict} />
          </div>
          <CardDescription>{v.action}</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <p className="text-sm" data-testid="verdict-text">{r.verdict.text}</p>
          <p className="text-sm text-muted-foreground">
            Holdout scalar score change: <strong className="tabular">{fmtSigned(r.holdout?.improvement_in_scalar_score ?? null, 4)}</strong> · validation re-check {r.validated_improvement ? "also improved" : "did not improve"} · {study.summary?.n_holdout_cases ?? "?"} holdout cases.
          </p>
        </CardContent>
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle as="h2">Gains</CardTitle>
            <CardDescription>Metrics that moved in the preferred direction on the holdout set.</CardDescription>
          </CardHeader>
          <CardContent>
            {improvements.length === 0 ? (
              <p className="text-sm text-muted-foreground">No metric improved.</p>
            ) : (
              <ul className="flex flex-wrap gap-1.5">
                {improvements.map((m) => {
                  const c = r.comparison?.[m];
                  return (
                    <li key={m}>
                      <Badge variant={c?.significant ? "success" : "neutral"}>
                        {metricMeta(m).label}
                        {c ? ` ${fmtMetric(m, c.baseline)} → ${fmtMetric(m, c.candidate)}` : ""}
                        {c?.significant ? " ✓" : ""}
                      </Badge>
                    </li>
                  );
                })}
              </ul>
            )}
            <p className="mt-2 text-xs text-muted-foreground">✓ = 95% bootstrap CI excludes zero.</p>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle as="h2">Trade-offs</CardTitle>
            <CardDescription>Regressions against the configured thresholds.</CardDescription>
          </CardHeader>
          <CardContent>
            {regs.length === 0 ? (
              <p className="text-sm text-muted-foreground">{r.regressions?.insufficient_data ? "Not enough samples to check." : "None detected."}</p>
            ) : (
              <ul className="flex flex-col gap-2">
                {regs.map((x) => (
                  <li key={x.metric} className="rounded-lg border border-destructive/40 p-2 text-sm">
                    <strong>{metricMeta(x.metric).label}</strong> {fmtMetric(x.metric, x.baseline)} → {fmtMetric(x.metric, x.candidate)}
                    <span className="block text-xs text-muted-foreground">{x.reason}</span>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Recommended configuration changes</CardTitle>
          <CardDescription>Winner (trial {r.winner.trial ?? "?"}, selected on the validation partition) vs baseline.</CardDescription>
        </CardHeader>
        <CardContent>{r.config_diff ? <ConfigDiffTable diff={r.config_diff} /> : null}</CardContent>
      </Card>

      <ExportPanel study={study} report={r} />
      <NotSupported id="rec-engine" label="Ranked next-experiment suggestions" reason="The backend serves grounded recommendations at GET /api/optimization/{id}/recommendations (see docs/ANALYTICS.md), but this screen is not wired to them yet; only the evidence-based verdict of a finished study is shown." />
    </div>
  );
}

export function RecommendationsScreen() {
  return (
    <StudyScope title="Recommendations" description="What the evidence supports for a finished study, and the gated, human-approved export." pollWhileRunning>
      {(study) => <Body study={study} />}
    </StudyScope>
  );
}
