"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { ChartFrame, CHART_COLORS } from "@/components/charts/chart-frame";
import { Callout, NotSupported, PageHeader, QueryBoundary, Stat } from "@/components/state";
import { useDatasetStats } from "@/lib/api/hooks";
import type { DatasetStats } from "@/lib/api/schemas";
import { fmtNumber, titleCase } from "@/lib/format";

function Distribution({ title, data, description }: { title: string; data: Record<string, number>; description: string }) {
  const rows = Object.entries(data).map(([name, count]) => ({ name: titleCase(name), count }));
  const total = rows.reduce((a, r) => a + r.count, 0);
  return (
    <ChartFrame
      title={title}
      description={description}
      summary={`${title}: ${rows.map((r) => `${r.name} ${r.count}`).join(", ")}.`}
      rows={rows}
      isEmpty={rows.length === 0}
      columns={[
        { header: "Group", cell: (r) => r.name },
        { header: "Cases", cell: (r) => r.count },
        { header: "Share", cell: (r) => `${total ? ((r.count / total) * 100).toFixed(1) : "0.0"}%` },
      ]}
    >
      <div className="h-64 w-full">
        <ResponsiveContainer width="100%" height="100%" minWidth={0}>
          <BarChart data={rows} margin={{ top: 8, right: 8, bottom: 4, left: 0 }}>
            <CartesianGrid stroke={CHART_COLORS.grid} strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey="name" stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} interval={0} />
            <YAxis allowDecimals={false} stroke={CHART_COLORS.axis} tick={{ fontSize: 12 }} width={36} />
            <Tooltip />
            <Bar dataKey="count" name="Cases" fill={CHART_COLORS.primary} isAnimationActive={false} />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </ChartFrame>
  );
}

function Body({ d }: { d: DatasetStats }) {
  const issues = d.quality.issues;
  return (
    <div className="grid gap-6">
      <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Stat label="Dataset" value={d.name} hint={`version ${d.version}`} />
        <Stat label="Cases" value={fmtNumber(d.n_cases)} hint={`${d.n_documents} source documents`} />
        <Stat label="Quality issues" value={issues.length} hint={issues.length === 0 ? "none detected" : `${issues.filter((i) => i.severity === "error").length} errors, ${issues.filter((i) => i.severity === "warning").length} warnings`} />
        <Stat label="Content hash" value={<span className="font-mono text-sm">{d.content_hash.slice(0, 12)}…</span>} hint="sha256 of dataset content" />
      </dl>

      {d.simulated ? <Callout tone="warning">{d.notice}</Callout> : null}

      <div className="grid gap-6 lg:grid-cols-2">
        <Distribution title="Partitions" description="Optimization sees train; the shortlist is validated on validation; holdout is evaluated exactly once." data={d.partitions} />
        <Distribution title="Question categories" description="Distribution of case categories across the whole dataset." data={d.category_distribution} />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Quality checks</CardTitle>
          <CardDescription>Duplicates, missing ground truth, invalid document references and category imbalance.</CardDescription>
        </CardHeader>
        <CardContent>
          {issues.length === 0 ? (
            <Callout tone="success">No quality issues detected.</Callout>
          ) : (
            <TableWrap label="Dataset quality issues">
              <Table>
                <thead>
                  <tr>
                    <Th>Severity</Th>
                    <Th>Check</Th>
                    <Th>Message</Th>
                    <Th>Cases</Th>
                  </tr>
                </thead>
                <tbody>
                  {issues.map((i, idx) => (
                    <tr key={`${i.kind}-${idx}`}>
                      <Td>
                        <Badge variant={i.severity === "error" ? "destructive" : "warning"}>{i.severity}</Badge>
                      </Td>
                      <Td className="font-mono text-xs">{i.kind}</Td>
                      <Td>{i.message}</Td>
                      <Td className="min-w-48 text-xs">
                        {i.case_ids.length === 0 ? (
                          "—"
                        ) : (
                          <details>
                            <summary className="min-h-11 cursor-pointer py-2 font-medium text-primary underline underline-offset-4">{i.case_ids.length} cases</summary>
                            <span className="font-mono">{i.case_ids.join(", ")}</span>
                          </details>
                        )}
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </TableWrap>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Import and versioning</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-4 md:grid-cols-2">
          <NotSupported id="ds-import" label="Import CSV / JSON / JSONL" reason="The backend serves POST /api/datasets/import (CSV/JSON/JSONL), but this screen is not wired to it yet; it only shows statistics of the built-in synthetic dataset. See docs/DATASETS.md." />
          <NotSupported id="ds-cases" label="Browse and edit cases" reason="GET /api/datasets/{id}/cases exists, but this screen is not wired to it yet and shows aggregates only. Holdout cases are deliberately never exposed to the optimization side." />
        </CardContent>
      </Card>
    </div>
  );
}

export function DatasetsScreen() {
  const q = useDatasetStats();
  return (
    <>
      <PageHeader title="Dataset Studio" description="Evaluation dataset used by every experiment: partitions, composition and data-quality checks." />
      <QueryBoundary query={q} loadingLabel="Loading dataset statistics" rows={4}>
        {(d) => <Body d={d} />}
      </QueryBoundary>
    </>
  );
}
