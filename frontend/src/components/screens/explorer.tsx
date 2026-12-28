"use client";

import { useRef, useState, type RefObject } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Field, Select } from "@/components/ui/form";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ParetoChart } from "@/components/charts/pareto-chart";
import { TrialScoreChart } from "@/components/charts/trial-score-chart";
import { MetricsTable } from "@/components/analysis/shared";
import { StudyScope } from "@/components/study/study-scope";
import { Callout, EmptyState, ErrorState, LoadingState, QueryBoundary } from "@/components/state";
import { useAllTrials, useBestTrials, usePareto, useTrials } from "@/lib/api/hooks";
import type { TrialQuery } from "@/lib/api/client";
import type { Study, Trial } from "@/lib/api/schemas";
import { fmtDate, fmtMetric, fmtNumber, fmtParamValue } from "@/lib/format";
import { changedKeys } from "@/lib/registry";

const PAGE_SIZE = 20;

function TrialDetail({ trial, baseline, onClose, returnFocusTo }: { trial: Trial | null; baseline: Record<string, string | number | boolean> | undefined; onClose: () => void; returnFocusTo: RefObject<HTMLElement | null> }) {
  const changed = trial && baseline ? changedKeys(baseline, trial.config) : [];
  return (
    <Dialog open={!!trial} onOpenChange={(o) => !o && onClose()}>
      <DialogContent
        onCloseAutoFocus={(e) => {
          // The dialog is opened programmatically (no Radix trigger), so hand focus back to the opener ourselves.
          e.preventDefault();
          returnFocusTo.current?.focus();
        }}
      >
        {trial ? (
          <>
            <DialogTitle className="text-lg font-semibold">Trial {trial.number}</DialogTitle>
            <DialogDescription className="text-sm text-muted-foreground">
              {trial.state} · partition {trial.partition ?? "—"} · {fmtDate(trial.created_at)}
              {trial.cached ? " · served from cache (cost 0)" : ""}
            </DialogDescription>
            {trial.error ? <ErrorState error={new Error(trial.error)} title="Trial failed" /> : null}
            {trial.violations.length > 0 ? (
              <Callout tone="danger" title="Constraint violations">
                <ul className="list-disc pl-4">{trial.violations.map((v) => <li key={v}>{v}</li>)}</ul>
              </Callout>
            ) : null}
            <h3 className="text-sm font-semibold">Configuration{baseline ? " (changed vs baseline in bold)" : ""}</h3>
            <TableWrap label="Trial configuration">
              <Table>
                <tbody>
                  {Object.entries(trial.config).map(([k, v]) => (
                    <tr key={k}>
                      <Td className="font-mono text-xs">{k}</Td>
                      <Td className={changed.includes(k) ? "font-bold" : ""}>{fmtParamValue(v)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </TableWrap>
            {Object.keys(trial.metrics).length > 0 ? (
              <>
                <h3 className="text-sm font-semibold">Metrics (train partition)</h3>
                <MetricsTable metrics={trial.metrics} label="Trial metrics" />
              </>
            ) : null}
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function TrialsTab({ study }: { study: Study }) {
  const [state, setState] = useState<"" | "complete" | "failed">("");
  const [sort, setSort] = useState<NonNullable<TrialQuery["sort"]>>("number");
  const [order, setOrder] = useState<"asc" | "desc">("asc");
  const [page, setPage] = useState(0);
  const [open, setOpen] = useState<Trial | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const q = useTrials(study.id, { limit: PAGE_SIZE, offset: page * PAGE_SIZE, sort, order, state: state || undefined }, { poll: study.status === "running" });
  const total = q.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const reset = <T,>(fn: (v: T) => void) => (v: T) => {
    fn(v);
    setPage(0);
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-3 sm:grid-cols-3">
        <Field id="tr-state" label="State">
          {(a) => (
            <Select {...a} value={state} onChange={(e) => reset(setState)(e.target.value as typeof state)}>
              <option value="">All</option>
              <option value="complete">Complete</option>
              <option value="failed">Failed</option>
            </Select>
          )}
        </Field>
        <Field id="tr-sort" label="Sort by">
          {(a) => (
            <Select {...a} value={sort} onChange={(e) => reset(setSort)(e.target.value as typeof sort)}>
              <option value="number">Trial number</option>
              <option value="score">Score</option>
              <option value="cost">Cost</option>
              <option value="created_at">Created</option>
            </Select>
          )}
        </Field>
        <Field id="tr-order" label="Order">
          {(a) => (
            <Select {...a} value={order} onChange={(e) => reset(setOrder)(e.target.value as typeof order)}>
              <option value="asc">Ascending</option>
              <option value="desc">Descending</option>
            </Select>
          )}
        </Field>
      </div>

      <QueryBoundary query={q} loadingLabel="Loading trials">
        {(d) =>
          d.items.length === 0 ? (
            <EmptyState title="No trials match" description={state ? "Try clearing the state filter." : "The study has not recorded any trial yet."} />
          ) : (
            <>
              <TableWrap label="Trials">
                <Table>
                  <thead>
                    <tr>
                      <Th>#</Th>
                      <Th>State</Th>
                      <Th className="text-right">Score</Th>
                      <Th>Retrieval</Th>
                      <Th className="text-right">Chunk</Th>
                      <Th className="text-right">Top K</Th>
                      <Th className="text-right">Correctness</Th>
                      <Th className="text-right">P95 latency</Th>
                      <Th className="text-right">Cost/query</Th>
                      <Th>
                        <span className="sr-only">Actions</span>
                      </Th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.items.map((t) => (
                      <tr key={t.id}>
                        <Td>{t.number}</Td>
                        <Td>
                          <Badge variant={t.state === "complete" ? (t.feasible ? "success" : "warning") : "destructive"}>{t.state === "complete" && !t.feasible ? "infeasible" : t.state}</Badge>
                        </Td>
                        <Td className="text-right">{t.score === null ? "—" : fmtNumber(t.score, 4)}</Td>
                        <Td>{fmtParamValue(t.config["retrieval_strategy"])}</Td>
                        <Td className="text-right">{fmtParamValue(t.config["chunk_size"])}</Td>
                        <Td className="text-right">{fmtParamValue(t.config["top_k"])}</Td>
                        <Td className="text-right">{fmtMetric("answer_correctness", t.metrics["answer_correctness"])}</Td>
                        <Td className="text-right">{fmtMetric("p95_latency_ms", t.metrics["p95_latency_ms"])}</Td>
                        <Td className="text-right">{fmtMetric("cost_per_query", t.metrics["cost_per_query"])}</Td>
                        <Td>
                          <Button size="sm" variant="outline" onClick={(e) => { opener.current = e.currentTarget; setOpen(t); }} aria-label={`Details for trial ${t.number}`}>
                            Details
                          </Button>
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </TableWrap>
              <nav aria-label="Trials pagination" className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm text-muted-foreground tabular" aria-live="polite">
                  Page {page + 1} of {pages} · {total} trial{total === 1 ? "" : "s"}
                </p>
                <div className="flex gap-2">
                  <Button variant="outline" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
                    Previous
                  </Button>
                  <Button variant="outline" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>
                    Next
                  </Button>
                </div>
              </nav>
            </>
          )
        }
      </QueryBoundary>
      <TrialDetail trial={open} baseline={study.summary?.baseline_config} onClose={() => setOpen(null)} returnFocusTo={opener} />
    </div>
  );
}

function BestTab({ study }: { study: Study }) {
  const q = useBestTrials(study.id, 5);
  const base = study.summary?.baseline_config;
  return (
    <QueryBoundary query={q} loadingLabel="Loading best trials">
      {(d) =>
        d.items.length === 0 ? (
          <EmptyState title="No feasible trial yet" description="Constraint-violating trials are never ranked as best." />
        ) : (
          <div className="grid gap-4">
            <p className="text-sm text-muted-foreground">Ranked by: {d.ranked_by}. Duplicate configurations are collapsed.</p>
            {d.items.map((t, i) => {
              const ch = base ? changedKeys(base, t.config) : Object.keys(t.config);
              return (
                <Card key={t.id}>
                  <CardHeader>
                    <CardTitle as="h3">
                      #{i + 1} · trial {t.number} · score {fmtNumber(t.score, 4)}
                    </CardTitle>
                    <CardDescription>
                      {ch.length} parameter{ch.length === 1 ? "" : "s"} differ from the baseline
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="flex flex-col gap-3">
                    <ul className="flex flex-wrap gap-1.5">
                      {ch.map((k) => (
                        <li key={k}>
                          <Badge variant="primary" className="font-mono">
                            {k}: {base ? `${fmtParamValue(base[k])} → ` : ""}
                            {fmtParamValue(t.config[k])}
                          </Badge>
                        </li>
                      ))}
                    </ul>
                    <dl className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
                      {(["answer_correctness", "faithfulness", "hallucination_rate", "p95_latency_ms", "cost_per_query"] as const).map((m) => (
                        <div key={m}>
                          <dt className="text-xs text-muted-foreground">{m}</dt>
                          <dd className="font-semibold tabular">{fmtMetric(m, t.metrics[m])}</dd>
                        </div>
                      ))}
                    </dl>
                  </CardContent>
                </Card>
              );
            })}
          </div>
        )
      }
    </QueryBoundary>
  );
}

function ParetoTab({ study }: { study: Study }) {
  const p = usePareto(study.id);
  const all = useAllTrials(study.id);
  if (p.isPending || all.isPending) return <LoadingState label="Loading Pareto frontier" />;
  if (p.isError) return <ErrorState error={p.error} onRetry={() => void p.refetch()} />;
  if (all.isError) return <ErrorState error={all.error} onRetry={() => void all.refetch()} />;
  if (p.data.metrics.length < 2) return <EmptyState title="Needs two or more objectives" description="This study optimized a single objective, so the frontier is just the best trial(s)." />;
  return (
    <div className="flex flex-col gap-4">
      <Callout title={`Strategy: ${p.data.strategy}`}>
        {p.data.strategy === "pareto" ? "NSGA-II searched the Pareto front directly (no scalarization)." : "This study optimized a weighted scalar score; the frontier below is computed afterwards over the raw objective values of feasible trials."}
      </Callout>
      <ParetoChart pareto={p.data} allTrials={all.data} />
    </div>
  );
}

function Body({ study }: { study: Study }) {
  const all = useAllTrials(study.id, { poll: study.status === "running" });
  return (
    <div className="flex flex-col gap-6">
      <Tabs defaultValue="trials">
        <TabsList aria-label="Explorer views">
          <TabsTrigger value="trials">Trials</TabsTrigger>
          <TabsTrigger value="best">Best configurations</TabsTrigger>
          <TabsTrigger value="pareto">Pareto frontier</TabsTrigger>
        </TabsList>
        <TabsContent value="trials">
          <TrialsTab study={study} />
        </TabsContent>
        <TabsContent value="best">
          <BestTab study={study} />
        </TabsContent>
        <TabsContent value="pareto">
          <ParetoTab study={study} />
        </TabsContent>
      </Tabs>
      {all.data ? <TrialScoreChart trials={all.data} baselineScore={study.summary?.baseline_score} /> : all.isPending ? <LoadingState label="Loading chart" rows={1} /> : null}
    </div>
  );
}

export function ExplorerScreen() {
  return (
    <StudyScope title="Experiment Explorer" description="Every trial the optimizer ran, ranked and filterable by the backend, plus the Pareto frontier." pollWhileRunning>
      {(study) => <Body study={study} />}
    </StudyScope>
  );
}
