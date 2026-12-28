"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { TrialScoreChart } from "@/components/charts/trial-score-chart";
import { ProtocolFlow } from "@/components/study/protocol-flow";
import { Field, Select } from "@/components/ui/form";
import { Callout, EmptyState, ErrorState, InlineLink, LoadingState, PageHeader, Stat } from "@/components/state";
import { useAllTrials, useStudy } from "@/lib/api/hooks";
import { useJob, useJobControl, useJobs } from "@/lib/api/hooks-platform";
import { isApiError, isMissingEndpoint } from "@/lib/api/errors";
import { useRun } from "@/lib/api/run-context";
import type { Study, Trial } from "@/lib/api/schemas";
import { isTerminal, jobActions, jobProgress, JOB_STATUSES, type Job } from "@/lib/api/schemas-platform";
import { fmtDate, fmtDuration, fmtMetric, fmtNumber, fmtSigned, shortId } from "@/lib/format";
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

const STATUS_VARIANT: Record<string, "primary" | "success" | "destructive" | "warning" | "neutral"> = {
  queued: "neutral",
  running: "primary",
  paused: "warning",
  succeeded: "success",
  failed: "destructive",
  cancelled: "neutral",
};

function JobPanel({ job }: { job: Job }) {
  const ctl = useJobControl();
  const acts = jobActions(job);
  const p = jobProgress(job);
  const errorText = job.error === null || job.error === undefined ? null : typeof job.error === "string" ? job.error : JSON.stringify(job.error);
  const result = job.result as { study_id?: string; n_trials?: number; stop_reason?: string; best_score?: number; holdout_improvement?: number } | null;
  return (
    <Card data-testid="job-panel">
      <CardHeader>
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle>Background job</CardTitle>
          <Badge variant={STATUS_VARIANT[job.status] ?? "neutral"} role="status" data-testid="job-status">
            {job.display_status}
          </Badge>
          <Badge variant="outline">
            attempt {job.attempt} / {job.max_attempts}
          </Badge>
        </div>
        <CardDescription>
          <span className="break-all font-mono text-xs">{job.id}</span> · tenant {job.tenant_id} · queued {fmtDate(job.created_at)}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <Stat label="State" value={job.display_status} hint={job.control !== "none" ? `${job.control} requested: honoured after the current trial` : undefined} />
          <Stat label="Trials this attempt" value={p.trials ?? "—"} hint={job.progress["last_trial"] !== undefined ? `last trial #${String(job.progress["last_trial"])}` : undefined} />
          <Stat label="Best score (this attempt)" value={p.best === null ? "—" : fmtNumber(p.best, 4)} hint="train partition" />
          <Stat label="Finished" value={job.finished_at ? fmtDate(job.finished_at) : "—"} />
        </dl>
        <div className="flex flex-wrap gap-2" role="group" aria-label="Job controls">
          <Button variant="outline" disabled={!acts.pause || ctl.isPending} onClick={() => ctl.mutate({ id: job.id, action: "pause" })}>
            Pause
          </Button>
          <Button variant="outline" disabled={!acts.resume || ctl.isPending} onClick={() => ctl.mutate({ id: job.id, action: "resume" })}>
            Resume
          </Button>
          <Button variant="outline" disabled={!acts.cancel || ctl.isPending} onClick={() => ctl.mutate({ id: job.id, action: "cancel" })}>
            Cancel job
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">Pause and cancel are cooperative: a running job stops after its current trial. Grid search keeps no checkpoint and cannot be paused.</p>
        {ctl.isError ? <ErrorState error={ctl.error} title="The job could not be changed" /> : null}
        {errorText ? <Callout tone="danger" title="The job reported an error">{errorText}</Callout> : null}
        {job.status === "succeeded" && result ? (
          <Callout tone="success" title="Job finished">
            Stopped on <strong>{result.stop_reason}</strong> after {result.n_trials} trials
            {typeof result.best_score === "number" ? `, best score ${fmtNumber(result.best_score, 4)}` : ""}
            {typeof result.holdout_improvement === "number" ? `, holdout change ${fmtSigned(result.holdout_improvement, 4)}` : ""}.
          </Callout>
        ) : null}
        {job.study_id ? (
          <div className="flex flex-wrap gap-2">
            <Button asChild size="sm" variant="outline">
              <Link href={`/explorer?study=${encodeURIComponent(job.study_id)}`}>Explore trials</Link>
            </Button>
            <Button asChild size="sm" variant="outline">
              <Link href={`/compare?study=${encodeURIComponent(job.study_id)}`}>Compare on holdout</Link>
            </Button>
            <Button asChild size="sm" variant="outline">
              <Link href={`/recommendations?study=${encodeURIComponent(job.study_id)}`}>Recommendations</Link>
            </Button>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

function JobsList({ selected }: { selected: string | null }) {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const PAGE_SIZE = 10;
  const q = useJobs({ limit: PAGE_SIZE, offset, status: status || undefined });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Background jobs</CardTitle>
        <CardDescription>Jobs of your tenant, newest first. Studies started with “Run in background” appear here.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <Field id="jobs-status" label="Status">
          {(a) => (
            <Select
              {...a}
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">All</option>
              {JOB_STATUSES.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </Select>
          )}
        </Field>
        {q.isPending ? <LoadingState label="Loading jobs" rows={2} /> : null}
        {q.isError ? (
          isMissingEndpoint(q.error) ? (
            <Callout title="Background jobs are not available">This backend has no /api/jobs endpoint (it predates the platform layer); studies can only be run synchronously.</Callout>
          ) : (
            <ErrorState error={q.error} onRetry={() => void q.refetch()} />
          )
        ) : null}
        {q.data ? (
          q.data.items.length === 0 ? (
            <EmptyState title="No jobs" description={<>Submit one from the <InlineLink href="/experiments/new">Experiment Builder</InlineLink> with “Run in background”.</>} />
          ) : (
            <>
              <TableWrap label="Background jobs">
                <Table>
                  <thead>
                    <tr>
                      <Th>Job</Th>
                      <Th>Status</Th>
                      <Th className="text-right">Trials</Th>
                      <Th>Created</Th>
                      <Th>Open</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {q.data.items.map((j) => (
                      <tr key={j.id} aria-current={j.id === selected ? "true" : undefined}>
                        <Td className="font-mono text-xs">{shortId(j.id, 8)}</Td>
                        <Td>
                          <Badge variant={STATUS_VARIANT[j.status] ?? "neutral"}>{j.display_status}</Badge>
                        </Td>
                        <Td className="text-right">{jobProgress(j).trials ?? "—"}</Td>
                        <Td>{fmtDate(j.created_at)}</Td>
                        <Td>
                          <Button asChild size="sm" variant={j.id === selected ? "default" : "outline"}>
                            <Link href={`/live?job=${encodeURIComponent(j.id)}`} aria-label={`Open job ${shortId(j.id, 8)}`} aria-current={j.id === selected ? "true" : undefined}>
                              Open
                            </Link>
                          </Button>
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </TableWrap>
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
                  Previous
                </Button>
                <Button variant="outline" disabled={offset + PAGE_SIZE >= q.data.total} onClick={() => setOffset(offset + PAGE_SIZE)}>
                  Next
                </Button>
                <span className="text-sm text-muted-foreground tabular">
                  {offset + 1}–{Math.min(offset + PAGE_SIZE, q.data.total)} of {q.data.total}
                </span>
              </div>
            </>
          )
        ) : null}
      </CardContent>
    </Card>
  );
}

export function LiveScreen() {
  const run = useRun();
  const sp = useSearchParams();
  const jobId = sp.get("job");
  const job = useJob(jobId);
  const remembered = studiesStore.use();
  const targetId = jobId ? (job.data?.study_id ?? null) : (run.studyId ?? (run.phase === "idle" ? (remembered[0]?.id ?? null) : null));
  const study = useStudy(targetId, { pollWhileRunning: true });
  const jobRunning = !!job.data && !isTerminal(job.data) && job.data.status === "running";
  const inFlight = run.phase === "running" || study.data?.status === "running" || study.data?.status === "created" || jobRunning;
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
      description="Trial-by-trial progress of the current study. Studies started with “Run in background” are jobs you can pause, resume and cancel; synchronous studies are followed by polling their evaluation and trial endpoints."
    />
  );

  const jobBlock = jobId ? (
    job.isPending ? (
      <LoadingState label="Loading job" rows={2} />
    ) : job.isError ? (
      <ErrorState error={job.error} onRetry={() => void job.refetch()} title={isApiError(job.error) && job.error.isNotFound ? "This job does not exist for your tenant" : undefined} />
    ) : (
      <JobPanel job={job.data} />
    )
  ) : null;

  if (!targetId && run.phase === "idle") {
    return (
      <>
        {header}
        <div className="grid gap-6">
          {jobBlock}
          {!jobId ? <EmptyState title="No study is running" description={<>Configure one in the <InlineLink href="/experiments/new">Experiment Builder</InlineLink> (or switch on demo mode and run the deterministic demo from the Overview).</>} /> : null}
          <JobsList selected={jobId} />
        </div>
      </>
    );
  }

  return (
    <>
      {header}
      <div className="grid gap-6">
        {jobBlock}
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
            {!jobId ? <p className="text-xs text-muted-foreground">This study runs synchronously and can only be waited out (bounded by its hard budget). Start it with “Run in background” in the Experiment Builder to get pause, resume and cancel.</p> : null}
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

        <JobsList selected={jobId} />
      </div>
    </>
  );
}
