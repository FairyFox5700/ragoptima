"use client";

import { RefreshCw } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/form";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { ChartFrame, CHART_COLORS } from "@/components/charts/chart-frame";
import { ConfigDiffTable, DeltaText } from "@/components/analysis/shared";
import { Callout, EmptyState, ErrorState, LoadingState, NotSupported, QueryBoundary } from "@/components/state";
import { useEvaluations } from "@/lib/api/hooks";
import {
  useComparisonById,
  useComparisons,
  useCreateComparison,
  useGenerateReportAnalytics,
  useImportance,
  useRecommendations,
  useRecompute,
  useSensitivity,
} from "@/lib/api/hooks-platform";
import { isMissingEndpoint } from "@/lib/api/errors";
import type { Evaluation } from "@/lib/api/schemas";
import type { PairedComparison, Recommendation } from "@/lib/api/schemas-analytics";
import { CompareRequest } from "@/lib/api/schemas-analytics";
import { downloadText } from "@/lib/download";
import { fmtDate, fmtMetric, fmtNumber, metricMeta, shortId } from "@/lib/format";

const CONFIDENCE_VARIANT: Record<string, "success" | "primary" | "warning" | "neutral"> = { high: "success", medium: "primary", low: "warning", insufficient: "neutral" };

const missingAnalytics = (id: string, label: string) => ({
  id,
  label,
  reason: `This backend has no ${label.toLowerCase()} endpoint (it predates the analytics API; see docs/ANALYTICS.md), so only what the study itself returned is shown.`,
});

function Provenance({ items }: { items: (string | null | undefined | false)[] }) {
  return <p className="text-xs text-muted-foreground">{items.filter(Boolean).join(" · ")}</p>;
}

// ----------------------------------------------------------------------------- importance + sensitivity
export function BackendImportance({ studyId, target }: { studyId: string; target: string }) {
  const q = useMemo(() => ({ target }), [target]);
  const imp = useImportance(studyId, q);
  const sens = useSensitivity(studyId, q);
  const reImp = useRecompute("importance", studyId, q);
  const reSens = useRecompute("sensitivity", studyId, q);
  const busy = reImp.isPending || reSens.isPending;

  return (
    <Card data-testid="backend-importance">
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Model-based parameter importance</CardTitle>
          <Button
            variant="outline"
            size="sm"
            disabled={busy || imp.isPending}
            onClick={() => {
              reImp.mutate();
              reSens.mutate();
            }}
          >
            <RefreshCw aria-hidden /> {busy ? "Recomputing…" : "Recompute"}
          </Button>
        </div>
        <CardDescription>Computed by the backend from train-partition trials only: variance explained (bias-corrected ω², bootstrap CI, Holm-adjusted permutation p-value) next to a random-forest permutation importance. Associations, never causes.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        <QueryBoundary query={imp} loadingLabel="Computing parameter importance" missing={missingAnalytics("ins-importance", "Parameter importance")}>
          {(a) => {
            const r = a.result;
            const ranked = r.parameters.filter((p) => p.rank !== null).sort((x, y) => (x.rank ?? 0) - (y.rank ?? 0));
            return (
              <div className="flex flex-col gap-4">
                {r.insufficient_data ? (
                  <Callout tone="warning" title="Not enough usable trials to rank parameters">
                    The backend refuses to rank below its minimum ({r.n_trials} usable trials here). Run more trials.
                  </Callout>
                ) : null}
                {r.warnings.map((w) => (
                  <Callout key={w} tone="warning">
                    {w}
                  </Callout>
                ))}
                {ranked.length > 0 ? (
                  <ChartFrame
                    title="Normalized importance"
                    description="Share of the total variance-explained effect across parameters (rank 1 = most important)."
                    summary={`Most important: ${ranked[0]!.param}, then ${ranked.slice(1, 3).map((p) => p.param).join(", ") || "none"}.`}
                    rows={ranked}
                    isEmpty={false}
                    columns={[
                      { header: "Rank", cell: (p) => p.rank },
                      { header: "Parameter", cell: (p) => p.param },
                      { header: "Normalized", cell: (p) => fmtNumber(p.normalized, 3) },
                    ]}
                  >
                    <div className="h-72 w-full">
                      <ResponsiveContainer width="100%" height="100%" minWidth={0}>
                        <BarChart data={ranked.map((p) => ({ name: p.param, v: Number((p.normalized ?? 0).toFixed(3)) }))} layout="vertical" margin={{ top: 8, right: 16, bottom: 4, left: 8 }}>
                          <CartesianGrid stroke={CHART_COLORS.grid} strokeDasharray="3 3" horizontal={false} />
                          <XAxis type="number" stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} />
                          <YAxis type="category" dataKey="name" width={150} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} />
                          <Tooltip />
                          <Bar dataKey="v" name="Normalized importance" fill={CHART_COLORS.primary} isAnimationActive={false} />
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  </ChartFrame>
                ) : null}
                {r.parameters.length > 0 ? (
                  <TableWrap label="Parameter importance">
                    <Table>
                      <thead>
                        <tr>
                          <Th>Rank</Th>
                          <Th>Parameter</Th>
                          <Th className="text-right">Effect (ω²)</Th>
                          <Th>95% CI</Th>
                          <Th className="text-right">Adj. p</Th>
                          <Th className="text-right">Permutation</Th>
                          <Th>Confidence</Th>
                          <Th className="text-right">Active n</Th>
                        </tr>
                      </thead>
                      <tbody>
                        {r.parameters.map((p) => (
                          <tr key={p.param}>
                            <Td>{p.rank ?? "—"}</Td>
                            <Td className="font-mono text-xs">
                              {p.param}
                              {p.notes.length > 0 ? <span className="mt-1 block font-sans text-xs text-muted-foreground">{p.notes.join("; ")}</span> : null}
                            </Td>
                            <Td className="text-right">{fmtNumber(p.effect, 3)}</Td>
                            <Td className="whitespace-nowrap text-xs">{p.effect_ci ? `[${fmtNumber(p.effect_ci[0], 2)}, ${fmtNumber(p.effect_ci[1], 2)}]` : "—"}</Td>
                            <Td className="text-right">{fmtNumber(p.p_adjusted, 3)}</Td>
                            <Td className="text-right">{fmtNumber(p.permutation_importance, 3)}</Td>
                            <Td>
                              <Badge variant={CONFIDENCE_VARIANT[p.confidence] ?? "neutral"}>{p.confidence}</Badge>
                            </Td>
                            <Td className="text-right">{p.n_active}</Td>
                          </tr>
                        ))}
                      </tbody>
                    </Table>
                  </TableWrap>
                ) : null}
                <Provenance
                  items={[
                    `${r.n_trials} trials`,
                    `sampling: ${r.sampling}`,
                    r.surrogate_oob_r2 !== null && `surrogate out-of-bag R² ${fmtNumber(r.surrogate_oob_r2, 2)}`,
                    r.method_agreement !== null && `method agreement ${fmtNumber(r.method_agreement, 2)}`,
                    r.constant_params.length > 0 && `constant: ${r.constant_params.join(", ")}`,
                    a.cached ? "served from storage" : "computed now",
                    r.meta?.data_scope,
                  ]}
                />
                <details>
                  <summary className="inline-flex min-h-11 cursor-pointer items-center text-sm font-semibold text-primary underline underline-offset-4">Caveats ({r.caveats.length})</summary>
                  <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
                    {r.caveats.map((c) => (
                      <li key={c}>{c}</li>
                    ))}
                  </ul>
                </details>
              </div>
            );
          }}
        </QueryBoundary>
        {reImp.isError ? <ErrorState error={reImp.error} title="Recompute failed" /> : null}

        {sens.isPending ? <LoadingState label="Computing sensitivity" rows={2} /> : null}
        {sens.isError && !isMissingEndpoint(sens.error) ? <ErrorState error={sens.error} onRetry={() => void sens.refetch()} /> : null}
        {sens.data ? (
          <section aria-labelledby="sens-h" className="flex flex-col gap-2">
            <h3 id="sens-h" className="text-sm font-semibold">
              Sensitivity profile
            </h3>
            <TableWrap label="Parameter sensitivity">
              <Table>
                <thead>
                  <tr>
                    <Th>Parameter</Th>
                    <Th>Trend</Th>
                    <Th>Best level</Th>
                    <Th className="text-right">Effect range</Th>
                    <Th className="text-right">Spearman</Th>
                    <Th>Reliable</Th>
                  </tr>
                </thead>
                <tbody>
                  {sens.data.result.parameters.map((p) => (
                    <tr key={p.param}>
                      <Td className="font-mono text-xs">{p.param}</Td>
                      <Td>{p.trend.replaceAll("_", " ")}</Td>
                      <Td>{p.best_level ?? "—"}</Td>
                      <Td className="text-right">{fmtNumber(p.effect_range, 3)}</Td>
                      <Td className="text-right">{fmtNumber(p.spearman, 2)}</Td>
                      <Td>{p.reliable ? <Badge variant="success">yes</Badge> : <Badge variant="neutral">no</Badge>}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </TableWrap>
            <Provenance items={[`${sens.data.result.n_trials} trials`, ...sens.data.result.warnings]} />
          </section>
        ) : null}
        {reSens.isError ? <ErrorState error={reSens.error} title="Recompute failed" /> : null}
      </CardContent>
    </Card>
  );
}

// ----------------------------------------------------------------------------- recommendations
function RecommendationCard({ r }: { r: Recommendation }) {
  return (
    <li className="flex flex-col gap-2 rounded-lg border bg-card p-4" data-testid="recommendation">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-base font-semibold">{r.title}</h3>
        <Badge variant="outline">{r.kind.replaceAll("_", " ")}</Badge>
        <Badge variant={CONFIDENCE_VARIANT[r.confidence] ?? "neutral"}>{r.confidence} confidence</Badge>
        <Badge variant="neutral">{r.causal_claim ? "causal claim" : "association only"}</Badge>
      </div>
      <p className="text-sm">{r.statement}</p>
      <p className="text-sm">
        <strong>Next step:</strong> {r.suggested_action}
      </p>
      <p className="text-xs text-muted-foreground">
        Evidence: {r.evidence.n_supporting} supporting trial{r.evidence.n_supporting === 1 ? "" : "s"}
        {r.evidence.supporting_trial_ids.length > 0 ? ` (#${r.evidence.supporting_trial_ids.slice(0, 8).join(", #")}${r.evidence.truncated || r.evidence.n_supporting > 8 ? ", …" : ""})` : ""}
        {r.evidence.n_comparison > 0 ? ` vs ${r.evidence.n_comparison} comparison trials` : ""}
        {r.evidence.p_value !== null ? ` · p ${fmtNumber(r.evidence.p_value, 3)}` : ""}.
      </p>
      {r.caveats.length > 0 ? (
        <details>
          <summary className="inline-flex min-h-11 cursor-pointer items-center text-sm font-semibold text-primary underline underline-offset-4">Caveats ({r.caveats.length})</summary>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {r.caveats.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </li>
  );
}

export function BackendRecommendations({ studyId }: { studyId: string }) {
  const q = useRecommendations(studyId);
  const re = useRecompute("recommendations", studyId, {});
  return (
    <section aria-labelledby="recs-h" className="flex flex-col gap-3" data-testid="backend-recommendations">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="recs-h" className="text-base font-semibold">
          Next-experiment suggestions
        </h2>
        <Button variant="outline" size="sm" disabled={re.isPending} onClick={() => re.mutate()}>
          <RefreshCw aria-hidden /> {re.isPending ? "Recomputing…" : "Recompute"}
        </Button>
      </div>
      <QueryBoundary query={q} loadingLabel="Generating recommendations" missing={missingAnalytics("rec-engine", "Recommendations")}>
        {(a) => (
          <div className="flex flex-col gap-3">
            <Callout title="Hypotheses to test, not conclusions">
              {a.result.disclaimer} Derived from {a.result.n_trials} train-partition trials ({a.result.data_scope}; holdout {a.result.uses_holdout ? "used" : "never used"}).
            </Callout>
            {a.result.warnings.map((w) => (
              <Callout key={w} tone="warning">
                {w}
              </Callout>
            ))}
            {a.result.recommendations.length === 0 ? (
              <EmptyState title="No recommendation" description="The backend found nothing it can ground in the trials." />
            ) : (
              <ul className="flex flex-col gap-3" aria-label="Recommendations">
                {a.result.recommendations.map((r) => (
                  <RecommendationCard key={r.id} r={r} />
                ))}
              </ul>
            )}
            <Provenance items={[`sampling: ${a.result.sampling}`, a.cached ? "served from storage" : "computed now", fmtDate(a.created_at)]} />
          </div>
        )}
      </QueryBoundary>
      {re.isError ? <ErrorState error={re.error} title="Recompute failed" /> : null}
    </section>
  );
}

// ----------------------------------------------------------------------------- paired comparison
const OUTCOME_VARIANT: Record<string, "success" | "destructive" | "warning" | "neutral"> = {
  better: "success",
  worse: "destructive",
  different: "warning",
  no_clear_difference: "neutral",
  insufficient_data: "neutral",
};

function ComparisonResult({ c }: { c: PairedComparison }) {
  const metrics = Object.values(c.metrics);
  return (
    <div className="flex flex-col gap-4" data-testid="paired-result">
      <Callout title={`${c.n_paired} paired ${c.partition} cases · confidence ${c.confidence}`}>{c.summary}</Callout>
      {c.warnings.map((w) => (
        <Callout key={w} tone="warning">
          {w}
        </Callout>
      ))}
      <section aria-labelledby={`pc-diff-${c.comparison_id}`}>
        <h3 id={`pc-diff-${c.comparison_id}`} className="mb-2 text-sm font-semibold">
          Configuration differences
        </h3>
        <ConfigDiffTable diff={c.config_diff} label="Compared configurations" />
      </section>
      {c.regression.has_regressions ? (
        <section aria-labelledby={`pc-reg-${c.comparison_id}`}>
          <h3 id={`pc-reg-${c.comparison_id}`} className="mb-2 text-sm font-semibold">
            Regression findings
          </h3>
          <ul className="flex flex-col gap-2">
            {c.regression.findings.map((f) => (
              <li key={`${f.metric}-${f.scope}`} className="rounded-lg border border-destructive/40 p-3 text-sm">
                <Badge variant={f.severity === "critical" ? "destructive" : "warning"}>
                  {f.status} · {f.severity}
                </Badge>{" "}
                <strong>{metricMeta(f.metric).label}</strong>: {f.reason}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <TableWrap label="Paired metric comparison">
        <Table>
          <thead>
            <tr>
              <Th>Metric</Th>
              <Th className="text-right">Baseline</Th>
              <Th className="text-right">Candidate</Th>
              <Th className="text-right">Δ</Th>
              <Th>95% CI of Δ</Th>
              <Th className="text-right">Adj. p</Th>
              <Th>Outcome</Th>
            </tr>
          </thead>
          <tbody>
            {metrics.map((m) => (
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
                <Td className="text-right">{fmtNumber(m.p_adjusted ?? null, 3)}</Td>
                <Td>
                  <Badge variant={OUTCOME_VARIANT[m.outcome ?? ""] ?? "neutral"}>{(m.outcome ?? (m.significant ? "significant" : "not significant")).replaceAll("_", " ")}</Badge>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      </TableWrap>
      <details>
        <summary className="inline-flex min-h-11 cursor-pointer items-center text-sm font-semibold text-primary underline underline-offset-4">Caveats ({c.caveats.length})</summary>
        <ul className="list-disc space-y-1 pl-5 text-sm">
          {c.caveats.map((x) => (
            <li key={x}>{x}</li>
          ))}
        </ul>
      </details>
      <Provenance items={[`comparison ${shortId(c.comparison_id)}`, `${c.n_unpaired_baseline + c.n_unpaired_candidate} unpaired cases ignored`, c.cached ? "served from storage" : "computed now"]} />
    </div>
  );
}

function evaluationLabel(e: Evaluation): string {
  return `${e.kind} · ${e.partition} · ${shortId(e.id)} · ${fmtDate(e.created_at)}`;
}

export function PairedComparisonPanel({ studyId }: { studyId: string }) {
  const evals = useEvaluations({ study_id: studyId, limit: 200 });
  const create = useCreateComparison();
  const saved = useComparisons(studyId);
  const [openId, setOpenId] = useState<string | null>(null);
  const opened = useComparisonById(openId);
  const [baseline, setBaseline] = useState("");
  const [candidate, setCandidate] = useState("");
  const [seed, setSeed] = useState("0");
  const [minPairs, setMinPairs] = useState("20");
  const [confidence, setConfidence] = useState("0.95");
  const [byCategory, setByCategory] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});

  const items = useMemo(() => evals.data?.items ?? [], [evals.data]);
  const partitionOf = (id: string) => items.find((e) => e.id === id)?.partition;

  function submit(e: FormEvent) {
    e.preventDefault();
    const parsed = CompareRequest.safeParse({ baseline_evaluation_id: baseline, candidate_evaluation_id: candidate, seed: Number(seed), min_pairs: Number(minPairs), confidence: Number(confidence), by_category: byCategory });
    const next: Record<string, string> = {};
    if (!parsed.success) for (const i of parsed.error.issues) next[String(i.path[0])] ??= i.message;
    if (baseline && candidate && baseline === candidate) next.candidate_evaluation_id = "Pick two different evaluations.";
    if (baseline && candidate && partitionOf(baseline) !== partitionOf(candidate)) next.candidate_evaluation_id = "Both evaluations must be on the same partition.";
    setErrors(next);
    if (Object.keys(next).length === 0 && parsed.success) create.mutate(parsed.data, { onSuccess: () => setOpenId(null) });
  }

  return (
    <Card data-testid="paired-panel">
      <CardHeader>
        <CardTitle>Compare two evaluations</CardTitle>
        <CardDescription>
          A paired comparison of two stored evaluations of this study on the same partition (matched by case): bootstrap CIs, Holm-adjusted p-values, effect sizes and a regression check. Comparing existing holdout evaluations is a descriptive read; no new holdout evaluation is run.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        <QueryBoundary query={evals} loadingLabel="Loading evaluations">
          {() =>
            items.length < 2 ? (
              <EmptyState title="Fewer than two evaluations" description="A comparison needs two stored evaluations of this study (the baseline and at least one more)." />
            ) : (
              <form onSubmit={submit} noValidate className="grid gap-4 md:grid-cols-2" aria-label="Compare evaluations">
                <Field id="pc-base" label="Baseline evaluation" error={errors.baseline_evaluation_id}>
                  {(a) => (
                    <Select {...a} value={baseline} onChange={(e) => setBaseline(e.target.value)}>
                      <option value="">Choose…</option>
                      {items.map((x) => (
                        <option key={x.id} value={x.id}>
                          {evaluationLabel(x)}
                        </option>
                      ))}
                    </Select>
                  )}
                </Field>
                <Field id="pc-cand" label="Candidate evaluation" error={errors.candidate_evaluation_id}>
                  {(a) => (
                    <Select {...a} value={candidate} onChange={(e) => setCandidate(e.target.value)}>
                      <option value="">Choose…</option>
                      {items.map((x) => (
                        <option key={x.id} value={x.id}>
                          {evaluationLabel(x)}
                        </option>
                      ))}
                    </Select>
                  )}
                </Field>
                <Field id="pc-seed" label="Seed" error={errors.seed}>
                  {(a) => <Input {...a} inputMode="numeric" value={seed} onChange={(e) => setSeed(e.target.value)} />}
                </Field>
                <Field id="pc-minpairs" label="Minimum pairs" hint="2–10000; metrics with fewer pairs are marked insufficient." error={errors.min_pairs}>
                  {(a) => <Input {...a} inputMode="numeric" value={minPairs} onChange={(e) => setMinPairs(e.target.value)} />}
                </Field>
                <Field id="pc-conf" label="Confidence level" hint="Between 0 and 1, e.g. 0.95." error={errors.confidence}>
                  {(a) => <Input {...a} inputMode="decimal" value={confidence} onChange={(e) => setConfidence(e.target.value)} />}
                </Field>
                <label className="flex min-h-11 items-center gap-2 self-end text-sm">
                  <input type="checkbox" className="size-5 accent-[var(--primary)]" checked={byCategory} onChange={(e) => setByCategory(e.target.checked)} />
                  Break down by question category
                </label>
                <div className="md:col-span-2">
                  <Button type="submit" disabled={create.isPending}>
                    {create.isPending ? "Comparing…" : "Compare evaluations"}
                  </Button>
                </div>
              </form>
            )
          }
        </QueryBoundary>
        <div aria-live="polite" className="flex flex-col gap-3">
          {create.isError ? <ErrorState error={create.error} title="The comparison could not be made" /> : null}
          {create.data ? <ComparisonResult c={create.data} /> : null}
        </div>

        <section aria-labelledby="saved-cmp-h" className="flex flex-col gap-2">
          <h3 id="saved-cmp-h" className="text-sm font-semibold">
            Saved comparisons of this study
          </h3>
          {saved.isPending ? <LoadingState label="Loading comparisons" rows={1} /> : null}
          {saved.isError ? (
            isMissingEndpoint(saved.error) ? (
              <NotSupported {...missingAnalytics("cmp-saved", "Comparisons")} />
            ) : (
              <ErrorState error={saved.error} onRetry={() => void saved.refetch()} />
            )
          ) : null}
          {saved.data ? (
            saved.data.items.length === 0 ? (
              <p className="text-sm text-muted-foreground">None yet.</p>
            ) : (
              <ul className="flex flex-col gap-2" aria-label="Saved comparisons">
                {saved.data.items.map((s) => (
                  <li key={s.comparison_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-2 text-sm">
                    <span className="min-w-0 flex-1">
                      <span className="font-mono text-xs">{shortId(s.comparison_id)}</span> · {fmtDate(s.created_at)}
                      <span className="block truncate text-xs text-muted-foreground" title={s.summary}>
                        {s.summary}
                      </span>
                    </span>
                    <Button variant="outline" size="sm" aria-label={`Open comparison ${shortId(s.comparison_id)}`} onClick={() => setOpenId(s.comparison_id)}>
                      Open
                    </Button>
                  </li>
                ))}
              </ul>
            )
          ) : null}
          {openId ? (
            <QueryBoundary query={opened} loadingLabel="Loading comparison">
              {(c) => <ComparisonResult c={c} />}
            </QueryBoundary>
          ) : null}
        </section>
      </CardContent>
    </Card>
  );
}

// ----------------------------------------------------------------------------- composed analytics report
export function AnalyticsReportPanel({ studyId }: { studyId: string }) {
  // No GET probe for an existing report: a 404 would be logged by the browser as a console error on every
  // visit. POST is idempotent (the backend answers `cached: true` when it already has the report).
  const gen = useGenerateReportAnalytics(studyId);
  const report = gen.data ?? null;
  const missing = gen.isError && isMissingEndpoint(gen.error);
  return (
    <Card data-testid="analytics-report">
      <CardHeader>
        <CardTitle>Analytics report</CardTitle>
        <CardDescription>The study report composed with every analysis (importance, sensitivity, correlations, interactions, trade-offs, recommendations). Analytics sections use train-partition trials only; the embedded study report keeps its single holdout evaluation.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {missing ? (
          <NotSupported {...missingAnalytics("rep-analytics", "Analytics report")} />
        ) : (
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => gen.mutate()} disabled={gen.isPending}>
              {gen.isPending ? "Generating…" : report ? "Regenerate analytics report" : "Generate analytics report"}
            </Button>
            {report ? (
              <Button variant="outline" onClick={() => downloadText(`analytics-report-${studyId}.json`, JSON.stringify(report, null, 2), "application/json")}>
                Download analytics JSON
              </Button>
            ) : null}
          </div>
        )}
        {gen.isError && !missing ? <ErrorState error={gen.error} title="The analytics report could not be generated" /> : null}
        {report ? (
          <div className="flex flex-col gap-4" aria-live="polite" data-testid="analytics-report-body">
            <dl className="grid grid-cols-2 gap-3 lg:grid-cols-3">
              {Object.entries(report.result.analysis_ids).map(([kind, id]) => (
                <div key={kind} className="rounded-lg border bg-card px-3 py-2">
                  <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{kind}</dt>
                  <dd className="font-mono text-xs">{shortId(id, 12)}</dd>
                </div>
              ))}
            </dl>
            <ul className="list-disc space-y-1 pl-5 text-sm">
              {Object.entries(report.result.data_scopes).map(([k, v]) => (
                <li key={k}>
                  <strong>{k}:</strong> {v}
                </li>
              ))}
            </ul>
            <div>
              <h3 className="mb-1 text-sm font-semibold">Limitations</h3>
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {report.result.limitations.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </div>
            <Provenance items={[`generated ${fmtDate(report.created_at)}`, report.cached ? "served from storage" : "computed now"]} />
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">Generating it computes (or fetches the stored) analyses for this study; it is idempotent.</p>
        )}
      </CardContent>
    </Card>
  );
}
