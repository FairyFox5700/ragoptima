"use client";

import { useState } from "react";
import { CartesianGrid, Legend, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis } from "recharts";
import { Field, Select } from "@/components/ui/form";
import type { Pareto, Trial } from "@/lib/api/schemas";
import { fmtMetric, metricMeta } from "@/lib/format";
import { ChartFrame, CHART_COLORS } from "./chart-frame";

interface Pt {
  number: number;
  x: number;
  y: number;
}

function points(trials: readonly Trial[], xm: string, ym: string): Pt[] {
  return trials.flatMap((t) => {
    const x = t.metrics[xm];
    const y = t.metrics[ym];
    return t.state === "complete" && x != null && y != null ? [{ number: t.number, x, y }] : [];
  });
}

export function ParetoChart({ pareto, allTrials }: { pareto: Pareto; allTrials: readonly Trial[] }) {
  const [xm, setXm] = useState(pareto.metrics[1] ?? pareto.metrics[0] ?? "");
  const [ym, setYm] = useState(pareto.metrics[0] ?? "");
  const front = points(pareto.items, xm, ym);
  const frontNums = new Set(front.map((p) => p.number));
  const rest = points(allTrials, xm, ym).filter((p) => !frontNums.has(p.number));
  const dir = (m: string) => pareto.directions[pareto.metrics.indexOf(m)] ?? "maximize";
  const label = (m: string) => `${metricMeta(m).label} (${dir(m)})`;

  return (
    <div className="flex flex-col gap-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field id="pareto-x" label="X axis">
          {(a) => (
            <Select {...a} value={xm} onChange={(e) => setXm(e.target.value)}>
              {pareto.metrics.map((m) => (
                <option key={m} value={m}>
                  {label(m)}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field id="pareto-y" label="Y axis">
          {(a) => (
            <Select {...a} value={ym} onChange={(e) => setYm(e.target.value)}>
              {pareto.metrics.map((m) => (
                <option key={m} value={m}>
                  {label(m)}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
      <ChartFrame
        title="Pareto frontier"
        description={pareto.note}
        summary={`${front.length} non-dominated trials plotted for ${label(xm)} against ${label(ym)}; ${rest.length} other trials shown in grey.`}
        rows={[...front.map((p) => ({ ...p, front: true })), ...rest.map((p) => ({ ...p, front: false }))]}
        isEmpty={front.length + rest.length === 0}
        columns={[
          { header: "Trial", cell: (r) => r.number },
          { header: label(xm), cell: (r) => fmtMetric(xm, r.x) },
          { header: label(ym), cell: (r) => fmtMetric(ym, r.y) },
          { header: "On frontier", cell: (r) => (r.front ? "yes" : "no") },
        ]}
      >
        <div className="h-80 w-full">
          <ResponsiveContainer width="100%" height="100%" minWidth={0}>
            <ScatterChart margin={{ top: 8, right: 12, bottom: 20, left: 0 }}>
              <CartesianGrid stroke={CHART_COLORS.grid} strokeDasharray="3 3" />
              <XAxis type="number" dataKey="x" name={metricMeta(xm).label} domain={["auto", "auto"]} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} tickFormatter={(v: number) => fmtMetric(xm, v)} label={{ value: label(xm), position: "insideBottom", offset: -12, fontSize: 12 }} />
              <YAxis type="number" dataKey="y" name={metricMeta(ym).label} domain={["auto", "auto"]} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} width={56} tickFormatter={(v: number) => fmtMetric(ym, v)} />
              <Tooltip cursor={{ strokeDasharray: "3 3" }} formatter={(v, n) => [fmtMetric(n === metricMeta(xm).label ? xm : ym, Number(v)), n]} />
              <Legend verticalAlign="top" height={28} />
              <Scatter name="Other trials" data={rest} fill={CHART_COLORS.muted} isAnimationActive={false} />
              <Scatter name="Pareto frontier" data={front} fill={CHART_COLORS.primary} isAnimationActive={false} />
            </ScatterChart>
          </ResponsiveContainer>
        </div>
      </ChartFrame>
    </div>
  );
}
