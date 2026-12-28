"use client";

import { CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from "recharts";
import type { Trial } from "@/lib/api/schemas";
import { fmtNumber } from "@/lib/format";
import { ChartFrame, CHART_COLORS } from "./chart-frame";

export interface ScorePoint {
  number: number;
  score: number;
  best: number;
  feasible: boolean;
}

/** Trial score per trial number + best-so-far (feasible trials only), computed from fetched trials. */
export function scorePoints(trials: readonly Trial[]): ScorePoint[] {
  const out: ScorePoint[] = [];
  let best = -Infinity;
  for (const t of [...trials].sort((a, b) => a.number - b.number)) {
    if (t.state !== "complete" || t.score === null) continue;
    if (t.feasible && t.score > best) best = t.score;
    out.push({ number: t.number, score: t.score, best: best === -Infinity ? t.score : best, feasible: t.feasible });
  }
  return out;
}

export function TrialScoreChart({ trials, baselineScore }: { trials: readonly Trial[]; baselineScore?: number | null }) {
  const pts = scorePoints(trials);
  const last = pts.at(-1);
  const summary = last
    ? `Scalar score per trial for ${pts.length} trials. Best so far ${fmtNumber(last.best, 4)}${baselineScore != null ? `; baseline ${fmtNumber(baselineScore, 4)}` : ""}.`
    : "No completed trials yet.";
  return (
    <ChartFrame
      title="Score by trial"
      description="Weighted normalized score on the train partition (higher is better). Optimizer-selected scores are optimistically biased; see the Comparison Studio for holdout results."
      summary={summary}
      rows={pts}
      isEmpty={pts.length === 0}
      emptyText="No completed trials yet."
      columns={[
        { header: "Trial", cell: (r) => r.number },
        { header: "Score", cell: (r) => fmtNumber(r.score, 4) },
        { header: "Best so far", cell: (r) => fmtNumber(r.best, 4) },
        { header: "Feasible", cell: (r) => (r.feasible ? "yes" : "no") },
      ]}
    >
      <div className="h-72 w-full">
        <ResponsiveContainer width="100%" height="100%" minWidth={0}>
          <ComposedChart data={pts} margin={{ top: 8, right: 12, bottom: 4, left: 0 }}>
            <CartesianGrid stroke={CHART_COLORS.grid} strokeDasharray="3 3" />
            <XAxis dataKey="number" type="number" domain={["dataMin", "dataMax"]} allowDecimals={false} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} label={{ value: "Trial", position: "insideBottom", offset: -2, fontSize: 12 }} />
            <YAxis domain={["auto", "auto"]} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} width={44} tickFormatter={(v: number) => v.toFixed(2)} />
            <Tooltip formatter={(v) => fmtNumber(Number(v), 4)} labelFormatter={(l) => `Trial ${String(l)}`} />
            <Legend verticalAlign="top" height={28} />
            <Scatter name="Trial score" dataKey="score" fill={CHART_COLORS.muted} isAnimationActive={false} />
            <Line name="Best so far" dataKey="best" type="stepAfter" stroke={CHART_COLORS.primary} strokeWidth={2.5} dot={false} isAnimationActive={false} />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </ChartFrame>
  );
}
