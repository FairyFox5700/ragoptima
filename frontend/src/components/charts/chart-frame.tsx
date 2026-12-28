"use client";

import type { ReactNode } from "react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { LoadingState } from "@/components/state";
import { useMounted } from "@/lib/use-mounted";

export const CHART_COLORS = {
  primary: "#0b5f58",
  secondary: "#b45309",
  muted: "#7b8794",
  danger: "#b42318",
  grid: "#d3d1c6",
  axis: "#4f5b67",
} as const;

export interface TableColumn<R> {
  header: string;
  cell: (r: R) => ReactNode;
}

/**
 * Chart card: Recharts renders only after mount (no SSR size warnings), `summary` gives screen-reader
 * users the takeaway, and the same data is always available as a table under a disclosure.
 */
export function ChartFrame<R>({
  title,
  description,
  summary,
  height = 300,
  rows,
  columns,
  children,
  isEmpty,
  emptyText = "No data to chart yet.",
}: {
  title: string;
  description?: string;
  summary: string;
  height?: number;
  rows: readonly R[];
  columns: TableColumn<R>[];
  children: ReactNode;
  isEmpty?: boolean;
  emptyText?: string;
}) {
  const mounted = useMounted();
  return (
    <Card>
      <CardHeader>
        <CardTitle as="h3">{title}</CardTitle>
        {description ? <CardDescription>{description}</CardDescription> : null}
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {isEmpty ? (
          <p className="text-sm text-muted-foreground">{emptyText}</p>
        ) : (
          <>
            <div role="img" aria-label={summary} className="w-full min-w-0" data-chart-height={height}>
              {mounted ? children : <LoadingState label="Loading chart" rows={1} />}
            </div>
            <details className="text-sm">
              <summary className="inline-flex min-h-11 cursor-pointer items-center font-medium text-primary underline underline-offset-4">View data as table</summary>
              <TableWrap label={`${title} data`} className="mt-2 max-h-80">
                <Table>
                  <thead>
                    <tr>
                      {columns.map((c) => (
                        <Th key={c.header}>{c.header}</Th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((r, i) => (
                      <tr key={i}>
                        {columns.map((c) => (
                          <Td key={c.header}>{c.cell(r)}</Td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </TableWrap>
            </details>
          </>
        )}
      </CardContent>
    </Card>
  );
}
