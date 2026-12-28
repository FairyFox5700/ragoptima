"use client";

import { Save, Trash2 } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import { ConfigDiffTable } from "@/components/analysis/shared";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/form";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { Callout, EmptyState, ErrorState, LoadingState, PageHeader, QueryBoundary } from "@/components/state";
import { useCapabilities, useParameters, useValidateConfig } from "@/lib/api/hooks";
import {
  useApplicationCapabilities,
  useApplications,
  useConfigurationDiff,
  useConfigurationHistory,
  useConfigurations,
  useConstraints,
  useCreateParameter,
  useDeleteParameter,
  useDeriveConfiguration,
  useParameterList,
  useSaveConfiguration,
} from "@/lib/api/hooks-catalog";
import { isMissingEndpoint } from "@/lib/api/errors";
import type { Parameter, ParamValue } from "@/lib/api/schemas";
import { CustomParameterCreate, type ConfigurationRecord } from "@/lib/api/schemas-catalog";
import { parseTags } from "@/lib/datasets";
import { fmtDate, fmtParamValue, shortId, titleCase } from "@/lib/format";
import { changedKeys, defaultsOf, isActive } from "@/lib/registry";

/** Editable draft: raw strings for numbers so partial typing is possible. */
type Draft = Record<string, string | boolean>;

function toDraft(values: Record<string, ParamValue>): Draft {
  return Object.fromEntries(Object.entries(values).map(([k, v]) => [k, typeof v === "number" ? String(v) : v]));
}

export function draftToValues(params: readonly Parameter[], draft: Draft): { values: Record<string, ParamValue>; errors: Record<string, string> } {
  const values: Record<string, ParamValue> = {};
  const errors: Record<string, string> = {};
  for (const p of params) {
    const raw = draft[p.id];
    if (raw === undefined) continue;
    if (p.type === "int" || p.type === "float") {
      const s = String(raw).trim();
      const n = Number(s);
      if (s === "" || !Number.isFinite(n)) errors[p.id] = "Enter a number.";
      else values[p.id] = n;
    } else if (p.type === "bool") {
      values[p.id] = raw === true || raw === "true";
    } else {
      const match = p.choices?.find((c) => String(c) === String(raw));
      values[p.id] = match ?? String(raw);
    }
  }
  return { values, errors };
}

function ParamControl({ p, draft, set, disabled }: { p: Parameter; draft: Draft; set: (v: string | boolean) => void; disabled: boolean }) {
  const id = `cfg-${p.id}`;
  const hint = [p.description, p.type !== "bool" && p.type !== "categorical" ? `Range ${p.minimum}–${p.maximum}${p.step ? `, step ${p.step}` : ""}.` : null].filter(Boolean).join(" ");
  return (
    <Field id={id} label={p.display_name} hint={hint}>
      {(aria) => {
        if (p.type === "bool") {
          return (
            <label className="flex min-h-11 items-center gap-3 rounded-lg border border-input bg-card px-3 text-sm">
              <input {...aria} type="checkbox" className="size-5 accent-[var(--primary)]" checked={draft[p.id] === true} disabled={disabled} onChange={(e) => set(e.target.checked)} />
              {draft[p.id] === true ? "Enabled" : "Disabled"}
            </label>
          );
        }
        if (p.type === "categorical") {
          return (
            <Select {...aria} value={String(draft[p.id] ?? "")} disabled={disabled} onChange={(e) => set(e.target.value)}>
              {p.choices?.map((c) => (
                <option key={String(c)} value={String(c)}>
                  {String(c)}
                </option>
              ))}
            </Select>
          );
        }
        return <Input {...aria} type="number" inputMode="decimal" min={p.minimum ?? undefined} max={p.maximum ?? undefined} step={p.step ?? "any"} value={String(draft[p.id] ?? "")} disabled={disabled} onChange={(e) => set(e.target.value)} />;
      }}
    </Field>
  );
}

// ----------------------------------------------------------------------------- saved configurations
function SavedConfigurations({ values, onLoad, applicationId }: { values: Record<string, ParamValue>; onLoad: (v: Record<string, ParamValue>) => void; applicationId: string | null }) {
  const list = useConfigurations();
  const derive = useDeriveConfiguration();
  const [baseId, setBaseId] = useState<string | null>(null);
  const [otherId, setOtherId] = useState<string>("");
  const [versionName, setVersionName] = useState("");
  const items = useMemo(() => list.data?.items ?? [], [list.data]);
  const base = items.find((c) => c.config_id === baseId) ?? null;
  const history = useConfigurationHistory(baseId);
  const diff = useConfigurationDiff(baseId, otherId || null);
  const edits = base ? changedKeys(base.values, values) : [];

  return (
    <Card>
      <CardHeader>
        <CardTitle>Saved configurations</CardTitle>
        <CardDescription>Immutable, content-hashed versions. Load one into the editor, save your edits as a new version, or diff two versions.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <QueryBoundary
          query={list}
          loadingLabel="Loading saved configurations"
          missing={{ id: "cfg-versions", label: "Saved configuration versions", reason: "This backend has no /api/configurations endpoint (it predates the catalog API), so configurations cannot be saved, versioned or diffed." }}
        >
          {() =>
            items.length === 0 ? (
              <EmptyState title="Nothing saved yet" description="Edit a configuration above and save it as the first version." />
            ) : (
              <TableWrap label="Saved configurations">
                <Table>
                  <thead>
                    <tr>
                      <Th>Name</Th>
                      <Th>Version</Th>
                      <Th>Hash</Th>
                      <Th>Tags</Th>
                      <Th>Saved</Th>
                      <Th>Select</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((c) => (
                      <tr key={c.config_id}>
                        <Td className="font-medium">{c.name ?? shortId(c.config_id)}</Td>
                        <Td>v{c.version}</Td>
                        <Td className="font-mono text-xs">{c.hash.slice(0, 10)}…</Td>
                        <Td>{c.tags.join(", ") || "—"}</Td>
                        <Td>{fmtDate(c.created_at)}</Td>
                        <Td>
                          <Button size="sm" variant={c.config_id === baseId ? "default" : "outline"} aria-pressed={c.config_id === baseId} aria-label={`${c.config_id === baseId ? "Selected" : "Select"} ${c.name ?? c.config_id}`} onClick={() => { setBaseId(c.config_id); setOtherId(""); }}>
                            {c.config_id === baseId ? "Selected" : "Select"}
                          </Button>
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </TableWrap>
            )
          }
        </QueryBoundary>

        {base ? (
          <div className="flex flex-col gap-4 rounded-lg border p-4" data-testid="config-detail">
            <p className="text-sm">
              <strong>{base.name ?? shortId(base.config_id)}</strong> · v{base.version} {base.application_id ? <Badge variant="outline">application {shortId(base.application_id)}</Badge> : null}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" onClick={() => onLoad(base.values)}>
                Load into editor
              </Button>
            </div>
            <form
              className="grid gap-3 sm:grid-cols-[1fr_auto] sm:items-end"
              onSubmit={(e: FormEvent) => {
                e.preventDefault();
                if (edits.length === 0) return;
                derive.mutate(
                  { id: base.config_id, overrides: Object.fromEntries(edits.map((k) => [k, values[k]!])), name: versionName.trim() || undefined },
                  { onSuccess: (c) => setBaseId(c.config_id) },
                );
              }}
            >
              <Field id="derive-name" label="Name of the new version (optional)" hint={edits.length === 0 ? "Change a value in the editor first: a version stores only your edits relative to this one." : `${edits.length} edited value(s) vs this version: ${edits.join(", ")}.`}>
                {(a) => <Input {...a} value={versionName} maxLength={200} onChange={(e) => setVersionName(e.target.value)} />}
              </Field>
              <Button type="submit" disabled={derive.isPending || edits.length === 0}>
                <Save aria-hidden /> {derive.isPending ? "Saving…" : "Save edits as new version"}
              </Button>
            </form>
            {derive.isError ? <ErrorState error={derive.error} /> : null}
            {derive.data ? <Callout tone="success" title={`Saved version v${derive.data.version}`}>{(derive.data.warnings ?? []).join(" ") || "No warnings."}</Callout> : null}

            <section aria-labelledby="hist-h">
              <h3 id="hist-h" className="mb-2 text-sm font-semibold">
                History
              </h3>
              <QueryBoundary query={history} loadingLabel="Loading history">
                {(h) => (
                  <ol className="flex flex-col gap-1 text-sm" aria-label="Version history">
                    {h.items.map((v: ConfigurationRecord) => (
                      <li key={v.config_id}>
                        v{v.version} · <span className="font-mono text-xs">{v.hash.slice(0, 10)}</span> · {fmtDate(v.created_at)} {v.name ? `· ${v.name}` : ""}
                      </li>
                    ))}
                  </ol>
                )}
              </QueryBoundary>
            </section>

            <section aria-labelledby="diff-h" className="flex flex-col gap-2">
              <h3 id="diff-h" className="text-sm font-semibold">
                Diff
              </h3>
              <Field id="diff-other" label="Compare with">
                {(a) => (
                  <Select {...a} value={otherId} onChange={(e) => setOtherId(e.target.value)}>
                    <option value="">Choose a configuration…</option>
                    {items
                      .filter((c) => c.config_id !== base.config_id)
                      .map((c) => (
                        <option key={c.config_id} value={c.config_id}>
                          {c.name ?? shortId(c.config_id)} · v{c.version}
                        </option>
                      ))}
                  </Select>
                )}
              </Field>
              {otherId ? (
                <QueryBoundary query={diff} loadingLabel="Computing diff">
                  {(d) => (
                    <div className="flex flex-col gap-2">
                      <p className="text-sm">
                        {d.same_hash ? <Badge variant="success">identical content</Badge> : <Badge variant="warning">{Object.keys(d.changes).length} changed</Badge>} {d.requires_reindex ? <Badge variant="warning">requires re-index</Badge> : null}
                      </p>
                      <ConfigDiffTable diff={d.changes} label="Configuration diff" />
                    </div>
                  )}
                </QueryBoundary>
              ) : null}
            </section>
          </div>
        ) : null}
        <p className="text-xs text-muted-foreground">Application filter in use: {applicationId ? shortId(applicationId) : "none"}.</p>
      </CardContent>
    </Card>
  );
}

// ----------------------------------------------------------------------------- custom parameters
function CustomParameters() {
  const custom = useParameterList({ source: "custom" });
  const constraints = useConstraints();
  const create = useCreateParameter();
  const del = useDeleteParameter();
  const [f, setF] = useState({ id: "", display_name: "", category: "custom", type: "int" as "int" | "float" | "bool" | "categorical", default: "", minimum: "", maximum: "", step: "", choices: "", tunable: true, requires_reindex: false, description: "" });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((cur) => ({ ...cur, [k]: v }));

  function submit(e: FormEvent) {
    e.preventDefault();
    const numeric = f.type === "int" || f.type === "float";
    const n = (s: string) => (s.trim() === "" ? null : Number(s));
    const choices = f.type === "categorical" ? f.choices.split(",").map((c) => c.trim()).filter(Boolean) : null;
    const def: ParamValue = f.type === "bool" ? f.default === "true" : numeric ? Number(f.default) : f.default;
    const candidate = {
      id: f.id,
      display_name: f.display_name,
      category: f.category,
      type: f.type,
      default: def,
      minimum: numeric ? n(f.minimum) : null,
      maximum: numeric ? n(f.maximum) : null,
      step: numeric ? n(f.step) : null,
      choices,
      tunable: f.tunable,
      requires_reindex: f.requires_reindex,
      description: f.description,
    };
    const next: Record<string, string> = {};
    if (numeric && (f.default.trim() === "" || !Number.isFinite(Number(f.default)))) next.default = "Enter a number.";
    if (f.type === "bool" && f.default !== "true" && f.default !== "false") next.default = "Use true or false.";
    if (f.type === "categorical" && (choices?.length ?? 0) < 2) next.choices = "List at least two choices, comma separated.";
    if (f.type === "categorical" && !choices?.includes(f.default)) next.default = "The default must be one of the choices.";
    const parsed = CustomParameterCreate.safeParse(candidate);
    if (!parsed.success) for (const i of parsed.error.issues) next[String(i.path[0] ?? "form")] ??= i.message;
    setErrors(next);
    if (Object.keys(next).length === 0 && parsed.success) create.mutate(parsed.data);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Custom parameters</CardTitle>
        <CardDescription>Application-specific knobs added to the registry. Built-in parameters are read-only. Custom parameters are shared by every tenant of a deployment.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <QueryBoundary
          query={custom}
          loadingLabel="Loading custom parameters"
          missing={{ id: "custom-params", label: "Custom parameters", reason: "This backend does not support custom parameters." }}
        >
          {(list) =>
            list.length === 0 ? (
              <p className="text-sm text-muted-foreground">No custom parameters defined.</p>
            ) : (
              <ul className="flex flex-col gap-2" aria-label="Custom parameters">
                {list.map((p) => (
                  <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-2 text-sm">
                    <span>
                      <strong>{p.display_name}</strong> <code className="font-mono text-xs">{p.id}</code> <Badge variant="outline">{p.type}</Badge> default {fmtParamValue(p.default)}
                    </span>
                    <Button variant="outline" size="sm" disabled={del.isPending} aria-label={`Delete parameter ${p.id}`} onClick={() => del.mutate(p.id)}>
                      <Trash2 aria-hidden /> Delete
                    </Button>
                  </li>
                ))}
              </ul>
            )
          }
        </QueryBoundary>
        {del.isError ? <ErrorState error={del.error} /> : null}

        <form onSubmit={submit} noValidate className="grid gap-4 md:grid-cols-3" aria-label="Add custom parameter">
          <Field id="cp-id" label="Id" hint="lowercase, digits, underscores" error={errors.id}>
            {(a) => <Input {...a} value={f.id} onChange={(e) => set("id", e.target.value)} autoComplete="off" />}
          </Field>
          <Field id="cp-name" label="Display name" error={errors.display_name}>
            {(a) => <Input {...a} value={f.display_name} onChange={(e) => set("display_name", e.target.value)} />}
          </Field>
          <Field id="cp-cat" label="Category" error={errors.category}>
            {(a) => <Input {...a} value={f.category} onChange={(e) => set("category", e.target.value)} />}
          </Field>
          <Field id="cp-type" label="Type">
            {(a) => (
              <Select {...a} value={f.type} onChange={(e) => set("type", e.target.value as typeof f.type)}>
                <option value="int">int</option>
                <option value="float">float</option>
                <option value="bool">bool</option>
                <option value="categorical">categorical</option>
              </Select>
            )}
          </Field>
          <Field id="cp-default" label="Default" error={errors.default}>
            {(a) => <Input {...a} value={f.default} onChange={(e) => set("default", e.target.value)} />}
          </Field>
          {f.type === "categorical" ? (
            <Field id="cp-choices" label="Choices" hint="Comma separated" error={errors.choices}>
              {(a) => <Input {...a} value={f.choices} onChange={(e) => set("choices", e.target.value)} />}
            </Field>
          ) : null}
          {f.type === "int" || f.type === "float" ? (
            <>
              <Field id="cp-min" label="Minimum">
                {(a) => <Input {...a} inputMode="decimal" value={f.minimum} onChange={(e) => set("minimum", e.target.value)} />}
              </Field>
              <Field id="cp-max" label="Maximum">
                {(a) => <Input {...a} inputMode="decimal" value={f.maximum} onChange={(e) => set("maximum", e.target.value)} />}
              </Field>
              <Field id="cp-step" label="Step">
                {(a) => <Input {...a} inputMode="decimal" value={f.step} onChange={(e) => set("step", e.target.value)} />}
              </Field>
            </>
          ) : null}
          <Field id="cp-desc" label="Description" className="md:col-span-3" error={errors.description}>
            {(a) => <Textarea {...a} rows={2} value={f.description} onChange={(e) => set("description", e.target.value)} />}
          </Field>
          <div className="flex flex-wrap gap-4 md:col-span-3">
            <label className="flex min-h-11 items-center gap-2 text-sm">
              <input type="checkbox" className="size-5 accent-[var(--primary)]" checked={f.tunable} onChange={(e) => set("tunable", e.target.checked)} /> Tunable by the optimizer
            </label>
            <label className="flex min-h-11 items-center gap-2 text-sm">
              <input type="checkbox" className="size-5 accent-[var(--primary)]" checked={f.requires_reindex} onChange={(e) => set("requires_reindex", e.target.checked)} /> Changing it requires re-indexing
            </label>
          </div>
          <div className="md:col-span-3">
            <Button type="submit" disabled={create.isPending}>
              {create.isPending ? "Adding…" : "Add parameter"}
            </Button>
          </div>
        </form>
        <div aria-live="polite">
          {create.isError ? <ErrorState error={create.error} title="The parameter was not added" /> : null}
          {create.data ? <Callout tone="success" title={`Added “${create.data.display_name}”`}>It now appears in the editor above and in the Experiment Builder.</Callout> : null}
        </div>

        <details>
          <summary className="inline-flex min-h-11 cursor-pointer items-center text-sm font-semibold text-primary underline underline-offset-4">Cross-parameter constraints</summary>
          <div className="mt-2">
            {constraints.isPending ? <LoadingState label="Loading constraints" rows={1} /> : null}
            {constraints.data ? (
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {constraints.data.items.map((c) => (
                  <li key={c.id}>
                    <code className="font-mono text-xs">{c.id}</code>: {c.message}
                  </li>
                ))}
              </ul>
            ) : null}
            {constraints.isError ? <p className="text-sm text-muted-foreground">{isMissingEndpoint(constraints.error) ? "Not available on this backend." : "Could not load constraints."}</p> : null}
          </div>
        </details>
      </CardContent>
    </Card>
  );
}

// ----------------------------------------------------------------------------- studio
function Studio({ params, legacyUnsupported }: { params: Parameter[]; legacyUnsupported: Set<string> }) {
  const defaults = useMemo(() => defaultsOf(params), [params]);
  const [edits, setEdits] = useState<Draft>({});
  const draft = useMemo<Draft>(() => ({ ...toDraft(defaults), ...edits }), [defaults, edits]);
  const setDraft = (fn: (d: Draft) => Draft) => setEdits((cur) => fn({ ...toDraft(defaults), ...cur }));
  const validate = useValidateConfig();
  const save = useSaveConfiguration();
  const apps = useApplications();
  const [appId, setAppId] = useState("");
  const appCaps = useApplicationCapabilities(appId || null, false);
  const [saveName, setSaveName] = useState("");
  const [saveDesc, setSaveDesc] = useState("");
  const [saveTags, setSaveTags] = useState("");
  const [saveError, setSaveError] = useState<string | null>(null);

  const unsupported = useMemo(() => (appId && appCaps.data ? new Set(appCaps.data.capabilities.unsupported_parameters) : legacyUnsupported), [appId, appCaps.data, legacyUnsupported]);
  const { values, errors } = draftToValues(params, draft);
  const changed = changedKeys(defaults, values);
  const categories = [...new Set(params.map((p) => p.category))];

  function onSave(e: FormEvent) {
    e.preventDefault();
    if (saveName.trim() === "") return setSaveError("Name is required.");
    if (Object.keys(errors).length > 0) return setSaveError("Fix the invalid values first.");
    setSaveError(null);
    save.mutate({ values, name: saveName.trim(), description: saveDesc.trim(), application_id: appId || null, tags: parseTags(saveTags) });
  }

  return (
    <div className="grid gap-6">
      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="flex flex-col gap-6">
          {categories.map((cat) => (
            <Card key={cat}>
              <CardHeader>
                <CardTitle>{titleCase(cat)}</CardTitle>
              </CardHeader>
              <CardContent className="grid gap-4 md:grid-cols-2">
                {params
                  .filter((p) => p.category === cat)
                  .map((p) => {
                    const active = isActive(p, values, params);
                    const off = !active || unsupported.has(p.id);
                    return (
                      <div key={p.id} className="flex min-w-0 flex-col gap-1">
                        <ParamControl p={p} draft={draft} set={(v) => setDraft((d) => ({ ...d, [p.id]: v }))} disabled={off} />
                        <div className="flex flex-wrap gap-1">
                          {p.source === "custom" ? <Badge variant="primary">custom</Badge> : null}
                          {p.requires_reindex ? <Badge variant="warning">re-index on change</Badge> : null}
                          {!active ? (
                            <Badge variant="neutral">
                              inactive: needs {Object.entries(p.depends_on).map(([d, vs]) => `${d} = ${vs.map(String).join("/")}`).join(", ")}
                            </Badge>
                          ) : null}
                          {unsupported.has(p.id) ? <Badge variant="destructive">not supported by the application</Badge> : null}
                          {errors[p.id] ? (
                            <Badge variant="destructive" role="alert">
                              {errors[p.id]}
                            </Badge>
                          ) : null}
                        </div>
                      </div>
                    );
                  })}
              </CardContent>
            </Card>
          ))}
        </div>

        <aside className="flex flex-col gap-4 xl:sticky xl:top-4 xl:self-start" aria-label="Validation">
          <Card>
            <CardHeader>
              <CardTitle>Validate</CardTitle>
              <CardDescription>The backend registry is the source of truth for ranges, steps and cross-parameter rules.</CardDescription>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              {apps.data ? (
                <Field id="cfg-app" label="Application" hint="Also checks the configuration against what this application supports.">
                  {(a) => (
                    <Select {...a} value={appId} onChange={(e) => { setAppId(e.target.value); validate.reset(); }}>
                      <option value="">Registry only</option>
                      {apps.data.items.map((x) => (
                        <option key={x.id} value={x.id}>
                          {x.name}
                        </option>
                      ))}
                    </Select>
                  )}
                </Field>
              ) : null}
              <Button disabled={validate.isPending || Object.keys(errors).length > 0} onClick={() => validate.mutate({ values, applicationId: appId || null })}>
                {validate.isPending ? "Validating…" : "Validate with backend"}
              </Button>
              <Button
                variant="outline"
                onClick={() => {
                  setEdits({});
                  validate.reset();
                }}
              >
                Reset to defaults
              </Button>
              <div aria-live="polite" className="flex flex-col gap-2">
                {validate.data ? (
                  validate.data.valid ? (
                    <Callout tone="success" title="Valid configuration">
                      {validate.data.requires_reindex ? "Applying it would require re-indexing the corpus." : "No re-indexing needed versus the defaults."}
                      {(validate.data.warnings ?? []).length > 0 ? (
                        <ul className="mt-1 list-disc pl-4">
                          {validate.data.warnings!.map((w) => (
                            <li key={w}>{w}</li>
                          ))}
                        </ul>
                      ) : null}
                      {(validate.data.unsupported_parameters ?? []).length > 0 ? <p className="mt-1">Unsupported by the application: {validate.data.unsupported_parameters!.join(", ")}.</p> : null}
                    </Callout>
                  ) : (
                    <Callout tone="danger" title="Invalid configuration">
                      <ul className="list-disc pl-4">
                        {validate.data.errors.map((e) => (
                          <li key={e}>{e}</li>
                        ))}
                      </ul>
                    </Callout>
                  )
                ) : null}
              </div>
              {validate.isError ? <ErrorState error={validate.error} /> : null}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Changes vs defaults</CardTitle>
            </CardHeader>
            <CardContent>
              {changed.length === 0 ? (
                <p className="text-sm text-muted-foreground">Nothing changed.</p>
              ) : (
                <ul className="flex flex-col gap-1 text-sm">
                  {changed.map((k) => (
                    <li key={k} className="flex flex-wrap items-baseline gap-1">
                      <code className="font-mono text-xs">{k}</code>
                      <span className="text-muted-foreground">{fmtParamValue(defaults[k])} →</span>
                      <strong>{fmtParamValue(values[k])}</strong>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Save configuration</CardTitle>
              <CardDescription>Stores the values above as an immutable version.</CardDescription>
            </CardHeader>
            <CardContent>
              <form onSubmit={onSave} noValidate className="flex flex-col gap-3" aria-label="Save configuration">
                <Field id="save-name" label="Name" error={saveError}>
                  {(a) => <Input {...a} value={saveName} maxLength={200} onChange={(e) => setSaveName(e.target.value)} autoComplete="off" />}
                </Field>
                <Field id="save-desc" label="Description">
                  {(a) => <Input {...a} value={saveDesc} maxLength={2000} onChange={(e) => setSaveDesc(e.target.value)} />}
                </Field>
                <Field id="save-tags" label="Tags" hint="Comma separated.">
                  {(a) => <Input {...a} value={saveTags} onChange={(e) => setSaveTags(e.target.value)} />}
                </Field>
                <Button type="submit" disabled={save.isPending}>
                  <Save aria-hidden /> {save.isPending ? "Saving…" : "Save configuration"}
                </Button>
                <div aria-live="polite">
                  {save.isError ? <ErrorState error={save.error} /> : null}
                  {save.data ? (
                    <Callout tone="success" title={`Saved “${save.data.name ?? shortId(save.data.config_id)}” v${save.data.version}`}>
                      {(save.data.warnings ?? []).join(" ") || "No warnings."}
                    </Callout>
                  ) : null}
                </div>
              </form>
            </CardContent>
          </Card>
        </aside>
      </div>

      <SavedConfigurations values={values} applicationId={appId || null} onLoad={(v) => setEdits(toDraft(v))} />
      <CustomParameters />
    </div>
  );
}

export function ConfigurationScreen() {
  const params = useParameters();
  const caps = useCapabilities();
  return (
    <>
      <PageHeader title="Configuration Studio" description="Edit a RAG configuration against the live parameter registry, validate it, save versions, diff them, and extend the registry with custom parameters." />
      <QueryBoundary query={params} loadingLabel="Loading parameter registry" rows={5}>
        {(p) => <Studio params={p} legacyUnsupported={new Set(caps.data?.unsupported_parameters ?? [])} />}
      </QueryBoundary>
    </>
  );
}
