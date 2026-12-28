"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { TrialScoreChart } from "@/components/charts/trial-score-chart";
import { ProtocolFlow } from "@/components/study/protocol-flow";
import { Callout, EmptyState, ErrorState, InlineLink, LoadingState, NotSupported, PageHeader, Stat } from "@/components/state";
import { useAllTrials, useStudy } from "@/lib/api/hooks";
import { useRun } from "@/lib/api/run-context";
import type { Study, Trial } from "@/lib/api/schemas";
import { fmtDuration, fmtMetric, fmtNumber, fmtSigned } from "@/lib/format";
import { protocolStages } from "@/lib/protocol";
import { studiesStore } from "@/lib/stores";

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

export function trialCostSum(trials: readonly Trial[]): number {
  return trials.reduce((a, t) => a + (t.cost ?? 0), 0);
}

export function bestFeasibleScore(trials: readonly Trial[]): number | null {
  const s = trials.filter((t) => t.state === "complete" && t.feasible && t.score !== null).map((t) => t.score as number);
  return s.length ? Math.max(...s) : null;
}

function BudgetBars({ study, trials, elapsedS }: { study: Study; trials: readonly Trial[]; elapsedS: number }) {
  const b = study.spec.budget;
  const cost = trialCostSum(trials);
  return (
    <div className="flex flex-col gap-3">
      {b.max_trials ? (
        <div>
          <p className="mb-1 flex justify-between text-sm">
            <span>Trials</span>
            <span className="tabular">
              {study.n_trials} / {b.max_trials}
            </span>
          </p>
          <Progress value={study.n_trials} max={b.max_trials} label="Trials used" />
        </div>
      ) : null}
      {b.max_seconds ? (
        <div>
          <p className="mb-1 flex justify-between text-sm">
            <span>Time</span>
            <span className="tabular">
              {fmtDuration(elapsedS)} / {fmtDuration(b.max_seconds)}
            </span>
          </p>
          <Progress value={elapsedS} max={b.max_seconds} label="Time budget used" />
        </div>
      ) : null}
      {b.max_cost ? (
        <div>
          <p className="mb-1 flex justify-between text-sm">
            <span>Trial cost</span>
            <span className="tabular">
              ${cost.toFixed(3)} / ${b.max_cost}
            </span>
          </p>
          <Progress value={cost} max={b.max_cost} label="Cost budget used" />
        </div>
      ) : null}
      {b.patience ? <p className="text-xs text-muted-foreground">Early stop after {b.patience} trials without improvement.</p> : null}
    </div>
  );
}

export function LiveScreen() {
  const run = useRun();
  const remembered = studiesStore.use();
  const targetId = run.studyId ?? (run.phase === "idle" ? (remembered[0]?.id ?? null) : null);
  const study = useStudy(targetId, { pollWhileRunning: true });
  const inFlight = run.phase === "running" || study.data?.status === "running" || study.data?.status === "created";
  const trials = useAllTrials(targetId, { poll: inFlight });
  const now = useNow(inFlight);

  const startedMs = run.startedAt ?? (study.data ? Date.parse(study.data.created_at.endsWith("Z") ? study.data.created_at : `${study.data.created_at}Z`) : now);
  const elapsedS = Math.max(0, (now - startedMs) / 1000);
  const list = trials.data ?? [];
  const best = bestFeasibleScore(list);
  const baseScore = study.data?.summary?.baseline_score ?? null;

  const header = (
    <PageHeader
      title="Live Optimization"
      description="Trial-by-trial progress of the current study. The backend runs studies synchronously, so progress is read by polling its evaluation and trial endpoints."
    />
  );

  if (!targetId && run.phase === "idle") {
    return (
      <>
        {header}
        <EmptyState title="No study is running" description={<>Configure one in the <InlineLink href="/experiments/new">Experiment Builder</InlineLink> (or switch on demo mode and run the deterministic demo from the Overview).</>} />
      </>
    );
  }

  return (
    <>
      {header}
      <div className="grid gap-6">
        {run.phase === "error" ? (
          <ErrorState
            error={run.error}
            title="The study request failed"
            onRetry={run.request ? () => run.start(run.request!) : undefined}
          />
        ) : null}

        <Card>
          <CardHeader>
            <div className="flex flex-wrap items-center gap-2">
              <CardTitle>{study.data?.name ?? run.request?.name ?? "Study"}</CardTitle>
              <Badge variant={inFlight ? "primary" : study.data?.status === "completed" ? "success" : "neutral"} role="status" data-testid="run-status">
                {inFlight ? "running" : (study.data?.status ?? run.phase)}
              </Badge>
              {study.data ? <Badge variant="outline">{study.data.algorithm}</Badge> : null}
            </div>
            <CardDescription>
              {inFlight && !targetId ? "Evaluating the baseline on the train partition… the study id appears as soon as the backend persists the baseline." : targetId ? <span className="font-mono text-xs">{targetId}</span> : null}
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-5">
            {inFlight && !study.data ? <LoadingState label="Waiting for the first trial" rows={2} /> : null}
            {study.isError ? <ErrorState error={study.error} onRetry={() => void study.refetch()} /> : null}
            {study.data ? (
              <>
                <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                  <Stat label="Elapsed" value={fmtDuration(elapsedS)} hint={inFlight ? "live" : "since start"} />
                  <Stat label="Trials" value={study.data.n_trials} hint={study.data.spec.budget.max_trials ? `of ${study.data.spec.budget.max_trials}` : "no trial cap"} />
                  <Stat label="Best score (train)" value={best === null ? "—" : fmtNumber(best, 4)} hint={baseScore !== null ? `baseline ${fmtNumber(baseScore, 4)} (${best === null ? "—" : fmtSigned(best - baseScore, 4)})` : undefined} />
                  <Stat label="Trial cost so far" value={`$${trialCostSum(list).toFixed(3)}`} hint="simulated" />
                </dl>
                <BudgetBars study={study.data} trials={list} elapsedS={elapsedS} />
              </>
            ) : null}
            <NotSupported id="live-control" label="Pause / resume / cancel" reason="Pause/resume/cancel exist only for background jobs (POST /api/jobs/{id}/pause|resume|cancel); studies started from this screen run synchronously and can only be waited out, bounded by their hard budget." />
          </CardContent>
        </Card>

        {run.phase === "done" && run.result ? (
          <Callout tone="success" title="Study finished">
            Stopped on <strong>{run.result.stop_reason}</strong> after {run.result.n_trials} trials. Search cost ${run.result.total_search_cost.toFixed(3)}.
            {run.result.winner_config ? ` Holdout score change ${fmtSigned(run.result.holdout_improvement ?? null, 4)}.` : " No candidate satisfied the constraints on the validation set."}
            <span className="mt-2 flex flex-wrap gap-2">
              <Button asChild size="sm">
                <Link href={`/compare?study=${encodeURIComponent(run.result.study_id)}`}>Compare on holdout</Link>
              </Button>
              <Button asChild size="sm" variant="outline">
                <Link href={`/explorer?study=${encodeURIComponent(run.result.study_id)}`}>Explore trials</Link>
              </Button>
              <Button asChild size="sm" variant="outline">
                <Link href={`/recommendations?study=${encodeURIComponent(run.result.study_id)}`}>Recommendation</Link>
              </Button>
            </span>
          </Callout>
        ) : null}

        <section aria-labelledby="proto-h">
          <h2 id="proto-h" className="mb-2 text-base font-semibold">
            Selection protocol
          </h2>
          <ProtocolFlow stages={protocolStages(study.data ?? null)} />
        </section>

        {targetId ? <TrialScoreChart trials={list} baselineScore={baseScore} /> : null}

        {list.length > 0 ? (
          <Card>
            <CardHeader>
              <CardTitle>Latest trials</CardTitle>
            </CardHeader>
            <CardContent>
              <TableWrap label="Latest trials">
                <Table>
                  <thead>
                    <tr>
                      <Th>#</Th>
                      <Th>State</Th>
                      <Th className="text-right">Score</Th>
                      <Th className="text-right">Correctness</Th>
                      <Th className="text-right">Cost</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {[...list].sort((a, b) => b.number - a.number).slice(0, 8).map((t) => (
                      <tr key={t.id}>
                        <Td>{t.number}</Td>
                        <Td>
                          <Badge variant={t.state === "complete" ? "success" : "destructive"}>{t.state}</Badge>
                          {t.cached ? <Badge className="ml-1">cached</Badge> : null}
                        </Td>
                        <Td className="text-right">{t.score === null ? "—" : fmtNumber(t.score, 4)}</Td>
                        <Td className="text-right">{fmtMetric("answer_correctness", t.metrics["answer_correctness"])}</Td>
                        <Td className="text-right">{t.cost === null ? "—" : `$${t.cost.toFixed(4)}`}</Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </TableWrap>
            </CardContent>
          </Card>
        ) : null}
      </div>
    </>
  );
}
