"use client";

import { useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, ReferenceLine, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/form";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { ChartFrame, CHART_COLORS } from "@/components/charts/chart-frame";
import { StudyScope } from "@/components/study/study-scope";
import { Callout, EmptyState, ErrorState, LoadingState, NotSupported } from "@/components/state";
import { useAllTrials, useParameters } from "@/lib/api/hooks";
import type { Parameter, Study, Trial } from "@/lib/api/schemas";
import { analyzeParameters, availableTargets, SCORE_TARGET, targetValue, type ParamInsight } from "@/lib/insights";
import { fmtNumber, fmtParamValue, metricMeta } from "@/lib/format";

function ConfidenceBadge({ c }: { c: ParamInsight["confidence"] }) {
  return <Badge variant={c === "moderate" ? "primary" : c === "weak" ? "warning" : "neutral"}>{c === "insufficient" ? "too few trials" : c === "weak" ? "weak evidence" : "moderate evidence"}</Badge>;
}

function NumericScatter({ trials, p, target }: { trials: readonly Trial[]; p: Parameter; target: string }) {
  const pts = trials.flatMap((t) => {
    const y = targetValue(t, target);
    const x = t.config[p.id];
    return t.state === "complete" && y !== null && typeof x === "number" ? [{ x, y, number: t.number }] : [];
  });
  const tname = target === SCORE_TARGET ? "Score" : metricMeta(target).label;
  return (
    <ChartFrame
      title={`${p.display_name} vs ${tname}`}
      description="One point per completed trial (all trials, including those where the parameter was inactive and held at its default)."
      summary={`${pts.length} trials: ${p.display_name} against ${tname}.`}
      rows={pts}
      isEmpty={pts.length === 0}
      columns={[
        { header: "Trial", cell: (r) => r.number },
        { header: p.display_name, cell: (r) => fmtNumber(r.x, 4) },
        { header: tname, cell: (r) => fmtNumber(r.y, 4) },
      ]}
    >
      <div className="h-72 w-full">
        <ResponsiveContainer width="100%" height="100%" minWidth={0}>
          <ScatterChart margin={{ top: 8, right: 12, bottom: 20, left: 0 }}>
            <CartesianGrid stroke={CHART_COLORS.grid} strokeDasharray="3 3" />
            <XAxis type="number" dataKey="x" name={p.display_name} domain={["auto", "auto"]} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} label={{ value: p.display_name, position: "insideBottom", offset: -12, fontSize: 12 }} />
            <YAxis type="number" dataKey="y" name={tname} domain={["auto", "auto"]} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} width={52} tickFormatter={(v: number) => fmtNumber(v, 2)} />
            <Tooltip cursor={{ strokeDasharray: "3 3" }} />
            <Scatter data={pts} fill={CHART_COLORS.primary} isAnimationActive={false} />
          </ScatterChart>
        </ResponsiveContainer>
      </div>
    </ChartFrame>
  );
}

function Body({ study }: { study: Study }) {
  const params = useParameters();
  const trials = useAllTrials(study.id);
  const [target, setTarget] = useState<string>(SCORE_TARGET);
  const [selected, setSelected] = useState<string>("");

  const insights = useMemo(() => (params.data && trials.data ? analyzeParameters(trials.data, params.data, target) : []), [params.data, trials.data, target]);
  const targets = useMemo(() => (trials.data ? availableTargets(trials.data) : []), [trials.data]);

  if (params.isPending || trials.isPending) return <LoadingState label="Loading trials for analysis" />;
  if (params.isError) return <ErrorState error={params.error} onRetry={() => void params.refetch()} />;
  if (trials.isError) return <ErrorState error={trials.error} onRetry={() => void trials.refetch()} />;
  const done = trials.data.filter((t) => t.state === "complete").length;
  if (done === 0) return <EmptyState title="No completed trials" description="Parameter insights need completed trials to analyse." />;

  const numeric = insights.filter((i) => i.kind === "numeric" && i.rho !== null).sort((a, b) => b.effect - a.effect);
  const categorical = insights.filter((i) => i.kind === "categorical" && i.levels.length > 0).sort((a, b) => b.effect - a.effect);
  const skipped = insights.filter((i) => (i.kind === "numeric" ? i.rho === null : i.levels.length < 2));
  const sel = params.data.find((p) => p.id === (selected || numeric[0]?.id));
  const tname = target === SCORE_TARGET ? "score" : metricMeta(target).label;

  return (
    <div className="grid gap-6">
      <Callout tone="warning" title="Descriptive, not causal">
        Computed in your browser from the {done} completed trials returned by the backend. Optimizers sample adaptively and parameters interact, so these are associations only. The backend has no importance/sensitivity module yet.
      </Callout>

      <Card>
        <CardContent className="grid gap-4 pt-4 sm:grid-cols-2">
          <Field id="ins-target" label="Analyse against" hint="Correlation direction follows the metric: for “lower is better” metrics, a negative value is good.">
            {(a) => (
              <Select {...a} value={target} onChange={(e) => setTarget(e.target.value)}>
                <option value={SCORE_TARGET}>Scalar score (higher is better)</option>
                {targets.map((t) => (
                  <option key={t} value={t}>
                    {metricMeta(t).label} ({metricMeta(t).higherIsBetter ? "higher" : "lower"} is better)
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field id="ins-param" label="Inspect numeric parameter">
            {(a) => (
              <Select {...a} value={sel?.id ?? ""} onChange={(e) => setSelected(e.target.value)} disabled={numeric.length === 0}>
                {numeric.map((n) => (
                  <option key={n.id} value={n.id}>
                    {n.display_name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </CardContent>
      </Card>

      <ChartFrame
        title={`Rank correlation with ${tname}`}
        description="Spearman ρ between a numeric parameter's value and the target, over trials where the parameter was active."
        summary={numeric.length ? `Strongest association: ${numeric[0]!.display_name} with ρ = ${numeric[0]!.rho!.toFixed(2)}.` : "No numeric parameter varied enough."}
        rows={numeric}
        isEmpty={numeric.length === 0}
        emptyText="No numeric parameter varied across at least two values in ≥ 3 trials."
        columns={[
          { header: "Parameter", cell: (r) => r.display_name },
          { header: "ρ", cell: (r) => fmtNumber(r.rho, 3) },
          { header: "Trials (n)", cell: (r) => r.n },
          { header: "Evidence", cell: (r) => r.confidence },
        ]}
      >
        <div className="h-72 w-full">
            <ResponsiveContainer width="100%" height="100%" minWidth={0}>
              <BarChart data={numeric.map((n) => ({ name: n.display_name, rho: Number(n.rho!.toFixed(3)) }))} layout="vertical" margin={{ top: 8, right: 16, bottom: 4, left: 8 }}>
                <CartesianGrid stroke={CHART_COLORS.grid} strokeDasharray="3 3" horizontal={false} />
                <XAxis type="number" domain={[-1, 1]} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} />
                <YAxis type="category" dataKey="name" width={120} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} />
                <Tooltip />
                <ReferenceLine x={0} stroke={CHART_COLORS.axis} />
                <Bar dataKey="rho" name="Spearman ρ" fill={CHART_COLORS.primary} isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
        </div>
      </ChartFrame>

      {sel ? <NumericScatter trials={trials.data} p={sel} target={target} /> : null}

      <Card>
        <CardHeader>
          <CardTitle>Categorical and boolean parameters</CardTitle>
          <CardDescription>Mean {tname} per level, over trials where the parameter was active.</CardDescription>
        </CardHeader>
        <CardContent>
          {categorical.length === 0 ? (
            <p className="text-sm text-muted-foreground">No categorical parameter was sampled.</p>
          ) : (
            <TableWrap label="Mean target per categorical level">
              <Table>
                <thead>
                  <tr>
                    <Th>Parameter</Th>
                    <Th>Level</Th>
                    <Th className="text-right">Trials</Th>
                    <Th className="text-right">Mean {tname}</Th>
                    <Th>Evidence</Th>
                  </tr>
                </thead>
                <tbody>
                  {categorical.flatMap((c) =>
                    c.levels.map((l, i) => (
                      <tr key={`${c.id}-${l.level}`}>
                        <Td className="font-medium">{i === 0 ? c.display_name : ""}</Td>
                        <Td>{fmtParamValue(l.level === "true" ? true : l.level === "false" ? false : l.level)}</Td>
                        <Td className="text-right">{l.n}</Td>
                        <Td className="text-right font-semibold">{fmtNumber(l.mean, 4)}</Td>
                        <Td>{i === 0 ? <ConfidenceBadge c={c.confidence} /> : null}</Td>
                      </tr>
                    )),
                  )}
                </tbody>
              </Table>
            </TableWrap>
          )}
        </CardContent>
      </Card>

      {skipped.length > 0 ? (
        <p className="text-sm text-muted-foreground">
          Not analysed (constant or fewer than two sampled values): {skipped.map((s) => s.display_name).join(", ")}.
        </p>
      ) : null}

      <NotSupported id="ins-importance" label="Model-based importance (fANOVA / SHAP)" reason="The backend serves GET /api/optimization/{id}/parameter-importance (see docs/ANALYTICS.md), but this screen is not wired to it yet. Only the descriptive statistics above are shown." />
    </div>
  );
}

export function InsightsScreen() {
  return (
    <StudyScope title="Parameter Insights" description="How each tunable parameter relates to the outcome across the trials of a study." pollWhileRunning>
      {(study) => <Body study={study} />}
    </StudyScope>
  );
}
