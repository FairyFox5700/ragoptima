"use client";

import { Trash2, Upload } from "lucide-react";
import { useMemo, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/form";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { ChartFrame, CHART_COLORS } from "@/components/charts/chart-frame";
import { Callout, EmptyState, ErrorState, LoadingState, NotSupported, PageHeader, QueryBoundary, Stat } from "@/components/state";
import { useDatasetStats } from "@/lib/api/hooks";
import {
  useCreateDataset,
  useDatasetCases,
  useDatasetQuality,
  useDatasets,
  useDatasetStatistics,
  useDatasetVersions,
  useDeleteDataset,
  useImportDataset,
} from "@/lib/api/hooks-catalog";
import { isMissingEndpoint } from "@/lib/api/errors";
import type { DatasetStats } from "@/lib/api/schemas";
import type { DatasetRecord } from "@/lib/api/schemas-catalog";
import { byteLength, formatFromFilename, MAX_IMPORT_BYTES, parseCasesJson, parseTags, previewRows } from "@/lib/datasets";
import { fmtDate, fmtNumber, shortId, titleCase } from "@/lib/format";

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

function IssuesTable({ issues }: { issues: DatasetStats["quality"]["issues"] }) {
  if (issues.length === 0) return <Callout tone="success">No quality issues detected.</Callout>;
  return (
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
  );
}

// ----------------------------------------------------------------------------- statistics (any dataset)
function StatsBody({ d }: { d: DatasetStats }) {
  const issues = d.quality.issues;
  const coverage = Object.entries(d.label_coverage ?? {}).filter(([, v]) => v !== null) as [string, number][];
  return (
    <div className="grid gap-6">
      <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Stat label="Dataset" value={d.name} hint={`version ${d.version}`} />
        <Stat label="Cases" value={fmtNumber(d.n_cases)} hint={`${d.n_documents ?? d.n_referenced_documents ?? 0} source documents`} />
        <Stat label="Quality issues" value={issues.length} hint={issues.length === 0 ? "none detected" : `${issues.filter((i) => i.severity === "error").length} errors, ${issues.filter((i) => i.severity === "warning").length} warnings`} />
        <Stat label="Content hash" value={<span className="font-mono text-sm">{d.content_hash.slice(0, 12)}…</span>} hint="sha256 of dataset content" />
      </dl>

      {d.simulated && d.notice ? <Callout tone="warning">{d.notice}</Callout> : null}

      <div className="grid gap-6 lg:grid-cols-2">
        <Distribution title="Partitions" description="Optimization sees train; the shortlist is validated on validation; holdout is evaluated exactly once." data={d.partitions} />
        <Distribution title="Question categories" description="Distribution of case categories across the whole dataset." data={d.category_distribution} />
      </div>

      {coverage.length > 0 || d.question_length ? (
        <Card>
          <CardHeader>
            <CardTitle>Label coverage</CardTitle>
            <CardDescription>Share of cases that carry each kind of ground truth{d.question_length ? `; questions are ${d.question_length.min_words}–${d.question_length.max_words} words (mean ${fmtNumber(d.question_length.mean_words, 1)})` : ""}.</CardDescription>
          </CardHeader>
          <CardContent>
            <ul className="flex flex-wrap gap-1.5">
              {coverage.map(([k, v]) => (
                <li key={k}>
                  <Badge variant="outline">
                    {k.replaceAll("_", " ")} {Math.round(v * 100)}%
                  </Badge>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle>Quality checks</CardTitle>
          <CardDescription>Duplicates, missing ground truth, invalid document references, partition sizes and category imbalance.</CardDescription>
        </CardHeader>
        <CardContent>
          <IssuesTable issues={issues} />
        </CardContent>
      </Card>
    </div>
  );
}

function Leakage({ id }: { id: string }) {
  const q = useDatasetQuality(id);
  if (q.isPending) return <LoadingState label="Scanning for leakage" rows={1} />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const l = q.data.leakage;
  return (
    <Callout tone={l.clean ? "success" : "danger"} title={l.clean ? "No train/validation/holdout leakage detected" : `${l.findings.length} leakage finding(s)`}>
      {l.near_duplicate_scan_skipped ? "The near-duplicate scan was skipped (dataset too large). " : `Near-duplicate threshold ${l.threshold}. `}
      {q.data.holdout_ids_hidden ? "Holdout case ids are hidden by the backend." : ""}
    </Callout>
  );
}

function Versions({ id }: { id: string }) {
  const q = useDatasetVersions(id);
  return (
    <QueryBoundary query={q} loadingLabel="Loading versions">
      {(v) => (
        <TableWrap label="Dataset versions">
          <Table>
            <thead>
              <tr>
                <Th>Version</Th>
                <Th>Source</Th>
                <Th>Hash</Th>
                <Th>Created</Th>
                <Th>Note</Th>
              </tr>
            </thead>
            <tbody>
              {v.items.map((x) => (
                <tr key={x.version}>
                  <Td>v{x.version}</Td>
                  <Td className="font-mono text-xs">{x.source}</Td>
                  <Td className="font-mono text-xs">{x.content_hash.slice(0, 12)}…</Td>
                  <Td>{fmtDate(x.created_at)}</Td>
                  <Td>{x.note || "—"}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        </TableWrap>
      )}
    </QueryBoundary>
  );
}

const PAGE = 10;

function CasesBrowser({ id }: { id: string }) {
  const [partition, setPartition] = useState<"" | "train" | "validation">("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const q = useDatasetCases(id, { limit: PAGE, offset, partition: partition || undefined, q: search.trim() || undefined });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Cases</CardTitle>
        <CardDescription>Browse train and validation cases. Holdout cases are never listed here: the backend hides them unless a reason is audited.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field id="cases-part" label="Partition">
            {(a) => (
              <Select
                {...a}
                value={partition}
                onChange={(e) => {
                  setPartition(e.target.value as typeof partition);
                  setOffset(0);
                }}
              >
                <option value="">Train + validation</option>
                <option value="train">Train</option>
                <option value="validation">Validation</option>
              </Select>
            )}
          </Field>
          <Field id="cases-q" label="Search questions">
            {(a) => (
              <Input
                {...a}
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setOffset(0);
                }}
              />
            )}
          </Field>
        </div>
        {q.isPending ? <LoadingState label="Loading cases" rows={3} /> : null}
        {q.isError ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
        {q.data ? (
          <>
            {q.data.items.length === 0 ? (
              <EmptyState title="No cases match" />
            ) : (
              <TableWrap label="Dataset cases">
                <Table>
                  <thead>
                    <tr>
                      <Th>Id</Th>
                      <Th>Question</Th>
                      <Th>Expected answer</Th>
                      <Th>Partition</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {q.data.items.map((c) => (
                      <tr key={c.id}>
                        <Td className="font-mono text-xs">{shortId(c.id, 12)}</Td>
                        <Td className="min-w-56">{c.question}</Td>
                        <Td className="min-w-56 text-muted-foreground">{c.expected_answer ?? "—"}</Td>
                        <Td>
                          <Badge>{c.partition ?? "unassigned"}</Badge>
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </TableWrap>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
                Previous
              </Button>
              <Button variant="outline" disabled={offset + PAGE >= q.data.total} onClick={() => setOffset(offset + PAGE)}>
                Next
              </Button>
              <span className="text-sm text-muted-foreground tabular">
                {q.data.total === 0 ? "0" : `${offset + 1}–${Math.min(offset + PAGE, q.data.total)}`} of {q.data.total}
                {q.data.n_holdout_cases_hidden ? ` · ${q.data.n_holdout_cases_hidden} holdout cases hidden` : ""}
              </span>
            </div>
          </>
        ) : null}
      </CardContent>
    </Card>
  );
}

function DeleteDataset({ ds, onDeleted }: { ds: DatasetRecord; onDeleted: () => void }) {
  const del = useDeleteDataset();
  const [confirm, setConfirm] = useState(false);
  if (ds.builtin) return <p className="text-sm text-muted-foreground">The built-in dataset is read-only.</p>;
  return (
    <div className="flex flex-col gap-2">
      {confirm ? (
        <div className="flex flex-wrap gap-2">
          <Button variant="destructive" disabled={del.isPending} onClick={() => del.mutate(ds.id, { onSuccess: onDeleted })}>
            <Trash2 aria-hidden /> {del.isPending ? "Deleting…" : `Confirm delete “${ds.name}”`}
          </Button>
          <Button variant="outline" onClick={() => setConfirm(false)}>
            Keep it
          </Button>
        </div>
      ) : (
        <div>
          <Button variant="outline" onClick={() => setConfirm(true)}>
            <Trash2 aria-hidden /> Delete dataset
          </Button>
        </div>
      )}
      {del.isError ? <ErrorState error={del.error} /> : null}
    </div>
  );
}

function SelectedDataset({ ds, onDeleted }: { ds: DatasetRecord; onDeleted: () => void }) {
  const stats = useDatasetStatistics(ds.id);
  return (
    <div className="grid gap-6">
      <QueryBoundary query={stats} loadingLabel="Loading dataset statistics" rows={4}>
        {(d) => <StatsBody d={d} />}
      </QueryBoundary>
      <Leakage id={ds.id} />
      <CasesBrowser id={ds.id} />
      <Card>
        <CardHeader>
          <CardTitle>Versions</CardTitle>
          <CardDescription>Editing never mutates: each change is a new immutable, content-hashed version that studies reference exactly.</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <Versions id={ds.id} />
          <DeleteDataset ds={ds} onDeleted={onDeleted} />
        </CardContent>
      </Card>
    </div>
  );
}

// ----------------------------------------------------------------------------- import / create
type Mode = "csv" | "json" | "jsonl" | "cases";

function ImportPanel({ onCreated }: { onCreated: (id: string) => void }) {
  const imp = useImportDataset();
  const create = useCreateDataset();
  const [mode, setMode] = useState<Mode>("csv");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState("");
  const [content, setContent] = useState("");
  const [partitioning, setPartitioning] = useState<"" | "auto" | "from_data">("");
  const [onError, setOnError] = useState<"reject" | "skip">("reject");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const file = useRef<HTMLInputElement>(null);
  const mutation = mode === "cases" ? create : imp;
  const result = mutation.data;

  async function onFile(e: ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (!f) return;
    if (f.size > MAX_IMPORT_BYTES) {
      setErrors({ content: `“${f.name}” is ${(f.size / 1048576).toFixed(1)} MiB; the backend accepts at most 10 MiB per import.` });
      return;
    }
    const text = await f.text();
    const fmt = formatFromFilename(f.name);
    if (fmt) setMode(fmt);
    setContent(text);
    if (name.trim() === "") setName(f.name.replace(/\.[^.]+$/, ""));
    setErrors({});
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const next: Record<string, string> = {};
    if (name.trim() === "") next.name = "Name is required.";
    if (content.trim() === "") next.content = "Paste the dataset or choose a file.";
    else if (byteLength(content) > MAX_IMPORT_BYTES) next.content = "The content exceeds the 10 MiB import limit.";
    let cases: Record<string, unknown>[] = [];
    if (mode === "cases" && !next.content) {
      const p = parseCasesJson(content);
      if (!p.ok) next.content = p.error;
      else cases = p.cases;
    }
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    const common = { name: name.trim(), description: description.trim(), tags: parseTags(tags), partitioning: partitioning || undefined, on_error: onError };
    const done = (r: { id: string }) => onCreated(r.id);
    if (mode === "cases") create.mutate({ ...common, cases }, { onSuccess: done });
    else imp.mutate({ ...common, format: mode, content }, { onSuccess: done });
  }

  const rows = useMemo(() => (content && mode !== "cases" ? previewRows(content, mode) : []), [content, mode]);

  return (
    <Card>
      <CardHeader>
        <CardTitle>Create a dataset</CardTitle>
        <CardDescription>
          Import CSV, JSON or JSONL (or paste cases as a JSON array). Content travels in the request body: ≤ 10 MiB, ≤ 20,000 rows. Without a partition column the backend splits train/validation/holdout deterministically and never splits duplicate questions.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} noValidate className="grid gap-4" aria-label="Create dataset">
          <div className="grid gap-4 md:grid-cols-3">
            <Field id="ds-name" label="Name" error={errors.name}>
              {(a) => <Input {...a} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoComplete="off" />}
            </Field>
            <Field id="ds-desc" label="Description">
              {(a) => <Input {...a} value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} />}
            </Field>
            <Field id="ds-tags" label="Tags" hint="Comma separated.">
              {(a) => <Input {...a} value={tags} onChange={(e) => setTags(e.target.value)} />}
            </Field>
            <Field id="ds-format" label="Format">
              {(a) => (
                <Select {...a} value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
                  <option value="csv">CSV (header row with a “question” column)</option>
                  <option value="json">JSON (array of case objects)</option>
                  <option value="jsonl">JSONL (one case per line)</option>
                  <option value="cases">Cases as JSON array (POST /api/datasets)</option>
                </Select>
              )}
            </Field>
            <Field id="ds-part" label="Partitioning" hint="Default: from the data's partition column if present, else automatic.">
              {(a) => (
                <Select {...a} value={partitioning} onChange={(e) => setPartitioning(e.target.value as typeof partitioning)}>
                  <option value="">Backend default</option>
                  <option value="auto">Automatic split (60/15/25, seeded)</option>
                  <option value="from_data">Use the partition column</option>
                </Select>
              )}
            </Field>
            <Field id="ds-onerror" label="Rows with problems" hint="“Skip” imports the valid rows and reports the rest.">
              {(a) => (
                <Select {...a} value={onError} onChange={(e) => setOnError(e.target.value as typeof onError)}>
                  <option value="reject">Reject the whole import</option>
                  <option value="skip">Skip bad rows</option>
                </Select>
              )}
            </Field>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <input ref={file} id="ds-file" type="file" aria-label="Choose a dataset file" tabIndex={-1} accept=".csv,.json,.jsonl,.ndjson,.txt,text/csv,application/json" className="sr-only" onChange={(e) => void onFile(e)} />
            <Button type="button" variant="outline" onClick={() => file.current?.click()}>
              <Upload aria-hidden /> Choose a file…
            </Button>
            <span className="text-sm text-muted-foreground">Read in your browser; nothing is uploaded until you press Create.</span>
          </div>
          <Field id="ds-content" label="Content" error={errors.content} hint={content ? `${fmtNumber(byteLength(content))} bytes` : undefined}>
            {(a) => <Textarea {...a} rows={8} value={content} onChange={(e) => setContent(e.target.value)} spellCheck={false} placeholder={mode === "csv" ? "question,expected_answer,category\nWhat is the notice period?,30 days,termination" : mode === "cases" ? '[{"question": "…", "expected_answer": "…"}]' : ""} />}
          </Field>
          {rows.length > 0 ? (
            <pre className="max-h-40 overflow-auto rounded-lg border bg-muted p-3 font-mono text-xs" tabIndex={0} aria-label="First rows">
              {rows.join("\n")}
            </pre>
          ) : null}
          <div>
            <Button type="submit" disabled={mutation.isPending}>
              {mutation.isPending ? "Creating…" : "Create dataset"}
            </Button>
          </div>
          <div aria-live="polite" className="flex flex-col gap-3">
            {mutation.isError ? <ErrorState error={mutation.error} title="The dataset was not created" /> : null}
            {result ? (
              <Callout tone="success" title={`Created “${result.name}” (${result.summary?.n_cases ?? "?"} cases)`}>
                Partitions: {Object.entries(result.summary?.partitions ?? {}).map(([k, v]) => `${k} ${v}`).join(", ") || "—"}.
                {result.skipped_rows > 0 ? ` ${result.skipped_rows} rows were skipped.` : ""}
                {result.warnings.length > 0 ? (
                  <ul className="mt-1 list-disc pl-5">
                    {result.warnings.map((w) => (
                      <li key={w}>{w}</li>
                    ))}
                  </ul>
                ) : null}
                {result.row_errors.length > 0 ? (
                  <ul className="mt-1 list-disc pl-5">
                    {result.row_errors.slice(0, 10).map((r, i) => (
                      <li key={i}>
                        {r.row ? `row ${r.row}` : "row ?"}
                        {r.field ? ` · ${r.field}` : ""}: {r.message}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </Callout>
            ) : null}
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

// ----------------------------------------------------------------------------- screen
function Catalog({ items, selected, onSelect }: { items: DatasetRecord[]; selected: string | null; onSelect: (id: string) => void }) {
  return (
    <ul className="grid gap-2 md:grid-cols-2 xl:grid-cols-3" aria-label="Datasets">
      {items.map((d) => (
        <li key={d.id}>
          <button
            type="button"
            aria-pressed={d.id === selected}
            onClick={() => onSelect(d.id)}
            className="flex min-h-11 w-full flex-col items-start gap-1 rounded-lg border bg-card p-3 text-left hover:bg-muted aria-pressed:border-primary aria-pressed:ring-2 aria-pressed:ring-primary"
          >
            <span className="font-semibold">{d.name}</span>
            <span className="flex flex-wrap gap-1.5">
              <Badge variant="outline">v{d.current_version}</Badge>
              {d.summary ? <Badge>{d.summary.n_cases} cases</Badge> : null}
              {d.builtin ? <Badge>built-in</Badge> : null}
              {d.tags.slice(0, 3).map((t) => (
                <Badge key={t} variant="primary">
                  {t}
                </Badge>
              ))}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** Backends without the catalog API: only the built-in dataset's statistics exist. */
function LegacyDemoDataset() {
  const q = useDatasetStats();
  return (
    <div className="grid gap-6">
      <NotSupported id="ds-import" label="Create / import datasets" reason="This backend has no /api/datasets endpoint (it predates the catalog API), so datasets cannot be created, imported or browsed. Statistics of the built-in dataset are shown." />
      <QueryBoundary query={q} loadingLabel="Loading dataset statistics" rows={4}>
        {(d) => <StatsBody d={d} />}
      </QueryBoundary>
    </div>
  );
}

export function DatasetsScreen() {
  const list = useDatasets();
  const [selected, setSelected] = useState<string | null>(null);
  const items = useMemo(() => list.data?.items ?? [], [list.data]);
  const current = items.find((d) => d.id === selected) ?? items.find((d) => d.id === "demo") ?? items[0] ?? null;

  let body;
  if (list.isPending) body = <LoadingState label="Loading datasets" rows={4} />;
  else if (list.isError && isMissingEndpoint(list.error)) body = <LegacyDemoDataset />;
  else if (list.isError) body = <ErrorState error={list.error} onRetry={() => void list.refetch()} />;
  else
    body = (
      <div className="grid gap-6">
        <Card>
          <CardHeader>
            <CardTitle>Datasets</CardTitle>
            <CardDescription>Evaluation datasets on this backend. Select one to see its composition, quality and cases. Datasets are shared by every tenant of a deployment.</CardDescription>
          </CardHeader>
          <CardContent>
            <Catalog items={items} selected={current?.id ?? null} onSelect={setSelected} />
          </CardContent>
        </Card>
        {current ? <SelectedDataset key={current.id} ds={current} onDeleted={() => setSelected(null)} /> : null}
        <ImportPanel onCreated={setSelected} />
        <Callout title="Using a dataset in a study">An imported dataset cannot yet be selected as the target of an optimization study: studies run against the built-in simulated dataset (docs/API.md, “Not in this API”).</Callout>
      </div>
    );

  return (
    <>
      <PageHeader title="Dataset Studio" description="Evaluation datasets: partitions, composition, data-quality checks, versions, and creating new datasets by import." />
      {body}
    </>
  );
}
