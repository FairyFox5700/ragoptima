"use client";

import { useMemo, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/form";
import { Callout, ErrorState, NotSupported, PageHeader, QueryBoundary } from "@/components/state";
import { useCapabilities, useParameters, useValidateConfig } from "@/lib/api/hooks";
import type { Parameter, ParamValue } from "@/lib/api/schemas";
import { fmtParamValue, titleCase } from "@/lib/format";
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

function Studio({ params, unsupported }: { params: Parameter[]; unsupported: Set<string> }) {
  const defaults = useMemo(() => defaultsOf(params), [params]);
  const [draft, setDraft] = useState<Draft>(() => toDraft(defaults));
  const validate = useValidateConfig();
  const { values, errors } = draftToValues(params, draft);
  const changed = changedKeys(defaults, values);
  const categories = [...new Set(params.map((p) => p.category))];

  return (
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
            <Button disabled={validate.isPending || Object.keys(errors).length > 0} onClick={() => validate.mutate(values)}>
              {validate.isPending ? "Validating…" : "Validate with backend"}
            </Button>
            <Button
              variant="outline"
              onClick={() => {
                setDraft(toDraft(defaults));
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

        <NotSupported id="save-config" label="Save configuration version" reason="The backend serves POST /api/configurations and /api/configurations/{id}/versions (see docs/API.md), but this screen is not wired to them yet; it only validates a configuration." />
      </aside>
    </div>
  );
}

export function ConfigurationScreen() {
  const params = useParameters();
  const caps = useCapabilities();
  return (
    <>
      <PageHeader title="Configuration Studio" description="Edit a RAG configuration against the live parameter registry and validate it with the backend." />
      <QueryBoundary query={params} loadingLabel="Loading parameter registry" rows={5}>
        {(p) => <Studio params={p} unsupported={new Set(caps.data?.unsupported_parameters ?? [])} />}
      </QueryBoundary>
    </>
  );
}
