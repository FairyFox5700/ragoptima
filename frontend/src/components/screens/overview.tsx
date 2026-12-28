"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Play } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState, ErrorState, InlineLink, LoadingState, PageHeader, QueryBoundary, Stat, Callout } from "@/components/state";
import { MetricsTable, HEADLINE_METRICS } from "@/components/analysis/shared";
import { useApi } from "@/lib/api/context";
import { useDatasetStats, useHealth, useRunBaseline, useStudy } from "@/lib/api/hooks";
import { useStudies } from "@/lib/api/hooks-platform";
import { isMissingEndpoint } from "@/lib/api/errors";
import type { StudyListItem } from "@/lib/api/schemas-platform";
import { useRun } from "@/lib/api/run-context";
import { DEMO_REQUEST } from "@/lib/demo";
import { fmtDate, fmtNumber, shortId } from "@/lib/format";
import { demoStore, studiesStore, type RememberedStudy } from "@/lib/stores";

/** Latest standalone baseline evaluation (kind=baseline without a study). */
function useLatestBaseline() {
  const api = useApi();
  return useQuery({
    queryKey: ["evaluations", "latest-baseline"],
    queryFn: async ({ signal }) => {
      const head = await api.evaluations({ kind: "baseline", limit: 1 }, { signal });
      if (head.total === 0) return null;
      const page = await api.evaluations({ kind: "baseline", limit: 50, offset: Math.max(0, head.total - 50) }, { signal });
      const standalone = page.items.filter((e) => e.study_id === null);
      return (standalone.length > 0 ? standalone : page.items).at(-1) ?? null;
    },
  });
}

function StudyRow({ s }: { s: RememberedStudy }) {
  const q = useStudy(s.id);
  return (
    <li className="flex flex-col gap-2 rounded-lg border bg-card p-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0">
        <p className="font-semibold">{s.name}</p>
        <p className="font-mono text-xs text-muted-foreground">{shortId(s.id, 13)}…</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {q.isPending ? <Badge>loading…</Badge> : null}
        {q.isError ? <Badge variant="destructive">not on this backend</Badge> : null}
        {q.data ? (
          <>
            <Badge variant={q.data.status === "completed" ? "success" : "primary"}>{q.data.status}</Badge>
            <span className="text-xs text-muted-foreground tabular">
              {q.data.algorithm} · {q.data.n_trials} trials · {fmtDate(q.data.created_at)}
            </span>
          </>
        ) : null}
        <Button asChild variant="outline" size="sm">
          <Link href={`/explorer?study=${encodeURIComponent(s.id)}`}>Explore</Link>
        </Button>
        <Button asChild variant="outline" size="sm">
          <Link href={`/reports?study=${encodeURIComponent(s.id)}`}>Report</Link>
        </Button>
      </div>
    </li>
  );
}

const STUDIES_PAGE = 6;

/** Which registered targets a listed study ran against (ids only; the list has no names). */
function targetLine(s: StudyListItem): string {
  const parts = [s.application_id ? `registered application ${shortId(s.application_id, 8)}` : "built-in demo application"];
  if (s.dataset_id) parts.push(`dataset ${shortId(s.dataset_id, 8)}${s.dataset_version ? ` v${s.dataset_version}` : ""}`);
  if (s.search_space_id) parts.push(`saved search space ${shortId(s.search_space_id, 8)}`);
  return parts.join(" · ");
}

function ServerStudies({ offset, setOffset }: { offset: number; setOffset: (n: number) => void }) {
  const q = useStudies({ limit: STUDIES_PAGE, offset });
  if (q.isPending) return <LoadingState label="Loading studies" rows={3} />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const { items, total } = q.data;
  if (items.length === 0 && offset === 0) return <EmptyState title="No studies yet" description={<>Start one from the <InlineLink href="/experiments/new">Experiment Builder</InlineLink>.</>} />;
  return (
    <>
      <ul className="flex flex-col gap-2" aria-label="Studies">
        {items.map((s) => (
          <li key={s.id} className="flex flex-col gap-2 rounded-lg border bg-card p-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0">
              <p className="font-semibold">{s.name}</p>
              <p className="font-mono text-xs text-muted-foreground">{shortId(s.id, 13)}…</p>
              <p className="text-xs text-muted-foreground" data-testid="study-target">
                {targetLine(s)}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={s.status === "completed" ? "success" : "primary"}>{s.status}</Badge>
              <span className="text-xs text-muted-foreground tabular">
                {s.algorithm} · {s.n_trials ?? "?"} trials · {fmtDate(s.created_at)}
              </span>
              <Button asChild variant="outline" size="sm">
                <Link href={`/explorer?study=${encodeURIComponent(s.id)}`}>Explore</Link>
              </Button>
              <Button asChild variant="outline" size="sm">
                <Link href={`/reports?study=${encodeURIComponent(s.id)}`}>Report</Link>
              </Button>
            </div>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - STUDIES_PAGE))}>
          Previous
        </Button>
        <Button variant="outline" disabled={offset + STUDIES_PAGE >= total} onClick={() => setOffset(offset + STUDIES_PAGE)}>
          Next
        </Button>
        <span className="text-sm text-muted-foreground tabular">
          {total === 0 ? "0" : `${offset + 1}–${Math.min(offset + STUDIES_PAGE, total)}`} of {total}
        </span>
      </div>
    </>
  );
}

export function OverviewScreen() {
  const router = useRouter();
  const health = useHealth();
  const stats = useDatasetStats();
  const baseline = useLatestBaseline();
  const runBaseline = useRunBaseline();
  const run = useRun();
  const studies = studiesStore.use();
  const demo = demoStore.use();
  const listProbe = useStudies({ limit: STUDIES_PAGE, offset: 0 });
  const serverList = !!listProbe.data || (listProbe.isError && !isMissingEndpoint(listProbe.error));
  const [offset, setOffset] = useState(0);

  return (
    <>
      <PageHeader
        title="Overview"
        description="State of the connected RAG application, its baseline quality, and the studies you have run."
        actions={
          demo ? (
            <Button
              onClick={() => {
                run.start(DEMO_REQUEST);
                router.push("/live");
              }}
              disabled={run.phase === "running"}
            >
              <Play aria-hidden /> Run deterministic demo study
            </Button>
          ) : (
            <Button asChild>
              <Link href="/experiments/new">
                <Play aria-hidden /> New experiment
              </Link>
            </Button>
          )
        }
      />

      <dl className="mb-6 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Stat
          label="Backend"
          value={health.isError ? "Unreachable" : health.data ? (health.data.status === "ok" ? "Healthy" : health.data.status) : "…"}
          hint={health.data ? `v${health.data.version} · database ${health.data.database}` : health.isError ? "see error below" : undefined}
        />
        <Stat label="Application" value={health.data ? (health.data.adapter.healthy ? "Connected" : "Unhealthy") : "…"} hint={health.data?.adapter.detail} />
        <Stat label="Dataset cases" value={stats.data ? fmtNumber(stats.data.n_cases) : "…"} hint={stats.data ? `${stats.data.n_documents} documents · ${stats.data.name}` : undefined} />
        <Stat label={serverList ? "Studies" : "Studies in this browser"} value={listProbe.data ? listProbe.data.total : studies.length} hint={listProbe.data ? "from GET /api/optimization" : "remembered ids"} />
      </dl>

      {health.isError ? <ErrorState className="mb-6" error={health.error} onRetry={() => void health.refetch()} /> : null}

      <div className="grid items-start gap-6 xl:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Baseline quality</CardTitle>
            <CardDescription>Latest standalone baseline evaluation of the default configuration on the train partition.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <QueryBoundary query={baseline} loadingLabel="Loading baseline">
              {(e) =>
                e ? (
                  <>
                    <p className="text-sm text-muted-foreground tabular">
                      {e.n_cases} cases · {e.n_errors} errors · cost ${e.cost.toFixed(4)} · {fmtDate(e.created_at)}
                    </p>
                    <MetricsTable metrics={e.metrics} only={HEADLINE_METRICS} label="Baseline metrics" sampleSizes={e.sample_sizes} />
                  </>
                ) : (
                  <EmptyState title="No baseline evaluation yet" description="Run the default configuration once to see where you start from." />
                )
              }
            </QueryBoundary>
            <div className="flex flex-wrap items-center gap-3">
              <Button onClick={() => runBaseline.mutate(undefined, { onSuccess: () => void baseline.refetch() })} disabled={runBaseline.isPending}>
                {runBaseline.isPending ? "Evaluating…" : "Run baseline evaluation"}
              </Button>
              <span className="text-xs text-muted-foreground">Calls POST /api/evaluations/baseline (evaluates all train cases).</span>
            </div>
            {runBaseline.isError ? <ErrorState error={runBaseline.error} /> : null}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Recent studies</CardTitle>
            <CardDescription>{serverList ? "Studies of your tenant on this backend, newest first." : "Studies started or opened in this browser."}</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {serverList ? (
              <ServerStudies offset={offset} setOffset={setOffset} />
            ) : listProbe.isPending ? (
              <LoadingState label="Loading studies" rows={3} />
            ) : studies.length === 0 ? (
              <EmptyState
                title="No studies yet"
                description={
                  <>
                    Start one from the <InlineLink href="/experiments/new">Experiment Builder</InlineLink>
                    {demo ? " or run the deterministic demo above" : ""}.
                  </>
                }
              />
            ) : (
              <ul className="flex flex-col gap-2">
                {studies.slice(0, 6).map((s) => (
                  <StudyRow key={s.id} s={s} />
                ))}
              </ul>
            )}
            {serverList ? null : <Callout title="API gap">This backend has no GET /api/optimization yet (the studies list), so this list is kept in this browser (per tenant). Studies are still verified against GET /api/optimization/{"{id}"}.</Callout>}
          </CardContent>
        </Card>
      </div>
    </>
  );
}
