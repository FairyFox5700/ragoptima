"use client";

import { Plug, RefreshCw, Trash2 } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/form";
import { Table, TableWrap, Td, Th } from "@/components/ui/table";
import { Callout, ErrorState, LoadingState, PageHeader, QueryBoundary, Stat } from "@/components/state";
import {
  useApplicationCapabilities,
  useApplications,
  useConnectorTypes,
  useDeleteApplication,
  usePreviewRequest,
  useRegisterApplication,
  useTestConnection,
  useValidateConnector,
} from "@/lib/api/hooks-catalog";
import { useCapabilities, useHealth, useParameters } from "@/lib/api/hooks";
import type { ApplicationRecord, ConnectorType } from "@/lib/api/schemas-catalog";
import { inlineSecretPaths, parseConfigJson, parseSpecJson, templateFor } from "@/lib/applications";
import { API_URL } from "@/lib/config";
import { fmtDate, fmtNumber } from "@/lib/format";

function BadgeList({ items, empty, variant = "neutral" }: { items: readonly string[]; empty: string; variant?: "neutral" | "primary" | "warning" }) {
  if (items.length === 0) return <p className="text-sm text-muted-foreground">{empty}</p>;
  return (
    <ul className="flex flex-wrap gap-1.5">
      {items.map((i) => (
        <li key={i}>
          <Badge variant={variant} className="font-mono">
            {i}
          </Badge>
        </li>
      ))}
    </ul>
  );
}

function lastTest(app: ApplicationRecord): { label: string; variant: "success" | "destructive" | "neutral" } {
  if (!app.last_test_at) return { label: "never tested", variant: "neutral" };
  const ok = typeof app.last_test === "object" && app.last_test !== null && (app.last_test as { ok?: unknown }).ok === true;
  return { label: `${ok ? "last test ok" : "last test failed"} · ${fmtDate(app.last_test_at)}`, variant: ok ? "success" : "destructive" };
}

// ----------------------------------------------------------------------------- selected application
function ConnectionTestPanel({ app }: { app: ApplicationRecord }) {
  const test = useTestConnection();
  const [query, setQuery] = useState("");
  return (
    <section aria-labelledby="test-h" className="flex flex-col gap-3">
      <h3 id="test-h" className="text-sm font-semibold">
        Connection test
      </h3>
      <form
        className="flex flex-col gap-3 sm:flex-row sm:items-end"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          test.mutate({ id: app.id, query: query.trim() || null });
        }}
      >
        <Field id="test-q" label="Sample question (optional)" hint="Sent to the application as one real query, under the server's egress policy." className="sm:flex-1">
          {(a) => <Input {...a} value={query} maxLength={2000} onChange={(e) => setQuery(e.target.value)} placeholder="What is the notice period?" />}
        </Field>
        <Button type="submit" disabled={test.isPending}>
          <Plug aria-hidden /> {test.isPending ? "Testing…" : "Test connection"}
        </Button>
      </form>
      <div aria-live="polite" className="flex flex-col gap-3">
        {test.isError ? <ErrorState error={test.error} /> : null}
        {test.data ? (
          <>
            <Callout tone={test.data.ok ? "success" : "danger"} title={test.data.ok ? "All steps passed" : "The connection test failed"}>
              {test.data.steps.length} steps in {fmtNumber(test.data.duration_ms, 1)} ms.
            </Callout>
            <TableWrap label="Connection test steps">
              <Table>
                <thead>
                  <tr>
                    <Th>Step</Th>
                    <Th>Result</Th>
                    <Th>Detail</Th>
                    <Th className="text-right">ms</Th>
                  </tr>
                </thead>
                <tbody>
                  {test.data.steps.map((s) => (
                    <tr key={s.step}>
                      <Td className="font-mono text-xs">{s.step}</Td>
                      <Td>
                        <Badge variant={s.ok ? "success" : "destructive"}>{s.ok ? "ok" : (s.error_code ?? "failed")}</Badge>
                      </Td>
                      <Td>{s.detail}</Td>
                      <Td className="text-right">{fmtNumber(s.duration_ms, 1)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </TableWrap>
            {test.data.sample ? (
              <p className="text-sm">
                Sample answer: <q>{test.data.sample.answer_preview}</q> · {test.data.sample.n_documents} documents · latency {test.data.sample.latency_ms === null ? "—" : `${fmtNumber(test.data.sample.latency_ms, 1)} ms`} ({test.data.sample.latency_source.replaceAll("_", " ")})
                {test.data.sample.simulated ? " · simulated" : ""}
              </p>
            ) : null}
          </>
        ) : null}
      </div>
    </section>
  );
}

function CapabilitiesPanel({ app }: { app: ApplicationRecord }) {
  const [live, setLive] = useState(false);
  const q = useApplicationCapabilities(app.id, live);
  return (
    <section aria-labelledby="cap-h" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="cap-h" className="text-sm font-semibold">
          Capabilities
        </h3>
        <label className="flex min-h-11 items-center gap-2 text-sm">
          <input type="checkbox" className="size-5 accent-[var(--primary)]" checked={live} onChange={(e) => setLive(e.target.checked)} />
          Run live discovery (contacts the application)
        </label>
      </div>
      <QueryBoundary query={q} loadingLabel="Loading capabilities">
        {(c) => {
          const caps = c.capabilities;
          const reasons = caps.unsupported_reasons ?? {};
          return (
            <div className="flex flex-col gap-4" data-testid="app-capabilities">
              <p className="text-xs text-muted-foreground">{c.live ? "Declared capabilities narrowed by live discovery." : "Declared in the application definition."}</p>
              <div>
                <h4 className="mb-1.5 text-sm font-semibold">Supported ({caps.supported_parameters.length})</h4>
                <BadgeList items={caps.supported_parameters} empty="None." variant="primary" />
              </div>
              <div>
                <h4 className="mb-1.5 text-sm font-semibold">Require re-indexing when changed</h4>
                <BadgeList items={caps.requires_reindex} empty="None." />
              </div>
              <div>
                <h4 className="mb-1.5 text-sm font-semibold">Infrastructure only (reported, never tuned)</h4>
                <BadgeList items={caps.requires_infrastructure_change} empty="None." />
              </div>
              <details>
                <summary className="inline-flex min-h-11 cursor-pointer items-center text-sm font-semibold text-primary underline underline-offset-4">Unsupported parameters ({caps.unsupported_parameters.length})</summary>
                <ul className="mt-2 flex flex-col gap-1 text-sm">
                  {caps.unsupported_parameters.map((p) => (
                    <li key={p}>
                      <code className="font-mono text-xs">{p}</code>
                      {reasons[p] ? <span className="text-muted-foreground"> — {reasons[p]}</span> : null}
                    </li>
                  ))}
                </ul>
              </details>
              {(caps.notes ?? []).map((n) => (
                <Callout key={n}>{n}</Callout>
              ))}
            </div>
          );
        }}
      </QueryBoundary>
    </section>
  );
}

function PreviewPanel({ app }: { app: ApplicationRecord }) {
  const preview = usePreviewRequest();
  const [query, setQuery] = useState("What is the notice period?");
  const [config, setConfig] = useState("");
  const [err, setErr] = useState<string | null>(null);
  function submit(e: FormEvent) {
    e.preventDefault();
    const cfg = parseConfigJson(config);
    if (!cfg.ok) return setErr(cfg.error);
    if (query.trim() === "") return setErr("Enter a question.");
    setErr(null);
    preview.mutate({ id: app.id, query: query.trim(), config: Object.keys(cfg.values).length > 0 ? cfg.values : undefined });
  }
  return (
    <section aria-labelledby="prev-h" className="flex flex-col gap-3">
      <h3 id="prev-h" className="text-sm font-semibold">
        Request preview
      </h3>
      <form onSubmit={submit} noValidate className="grid gap-3 md:grid-cols-2">
        <Field id="prev-q" label="Question" error={err}>
          {(a) => <Input {...a} value={query} maxLength={2000} onChange={(e) => setQuery(e.target.value)} />}
        </Field>
        <Field id="prev-cfg" label="Configuration overrides (JSON, optional)" hint='e.g. {"top_k": 7}'>
          {(a) => <Textarea {...a} rows={2} value={config} onChange={(e) => setConfig(e.target.value)} spellCheck={false} />}
        </Field>
        <div>
          <Button type="submit" variant="secondary" disabled={preview.isPending}>
            {preview.isPending ? "Building…" : "Preview request"}
          </Button>
        </div>
      </form>
      <div aria-live="polite" className="flex flex-col gap-2">
        {preview.isError ? <ErrorState error={preview.error} /> : null}
        {preview.data ? (
          <>
            <p className="text-sm">
              <Badge variant="neutral">{preview.data.sent ? "sent" : "not sent"}</Badge> <span className="break-all font-mono text-xs">{preview.data.method} {preview.data.url}</span>
            </p>
            <pre className="max-h-72 overflow-auto rounded-lg border bg-muted p-3 font-mono text-xs" tabIndex={0} aria-label="Request preview">
              {JSON.stringify({ headers: preview.data.headers, query: preview.data.query, body: preview.data.body, configuration: preview.data.configuration }, null, 2)}
            </pre>
            <p className="text-xs text-muted-foreground">Credentials are masked by the backend. Nothing was sent to the application.</p>
          </>
        ) : null}
      </div>
    </section>
  );
}

function DeletePanel({ app, onDeleted }: { app: ApplicationRecord; onDeleted: () => void }) {
  const del = useDeleteApplication();
  const [confirm, setConfirm] = useState(false);
  if (app.builtin) return <p className="text-sm text-muted-foreground">The built-in application is read-only.</p>;
  return (
    <section aria-labelledby="del-h" className="flex flex-col gap-2">
      <h3 id="del-h" className="text-sm font-semibold">
        Remove
      </h3>
      <div className="flex flex-wrap gap-2">
        {confirm ? (
          <>
            <Button variant="destructive" disabled={del.isPending} onClick={() => del.mutate(app.id, { onSuccess: onDeleted })}>
              <Trash2 aria-hidden /> {del.isPending ? "Deleting…" : `Confirm delete “${app.name}”`}
            </Button>
            <Button variant="outline" onClick={() => setConfirm(false)}>
              Keep it
            </Button>
          </>
        ) : (
          <Button variant="outline" onClick={() => setConfirm(true)}>
            <Trash2 aria-hidden /> Delete application
          </Button>
        )}
      </div>
      {del.isError ? <ErrorState error={del.error} /> : null}
    </section>
  );
}

function ApplicationDetail({ app, onDeleted }: { app: ApplicationRecord; onDeleted: () => void }) {
  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle>{app.name}</CardTitle>
          <Badge variant="outline">{app.type}</Badge>
          {app.builtin ? <Badge variant="neutral">built-in</Badge> : null}
        </div>
        <CardDescription>
          {app.description || "No description."} <span className="break-all font-mono text-xs">{app.id}</span>
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-6">
        <ConnectionTestPanel key={`t-${app.id}`} app={app} />
        <CapabilitiesPanel key={`c-${app.id}`} app={app} />
        {app.builtin ? null : <PreviewPanel key={`p-${app.id}`} app={app} />}
        <DeletePanel key={`d-${app.id}`} app={app} onDeleted={onDeleted} />
      </CardContent>
    </Card>
  );
}

// ----------------------------------------------------------------------------- register
function RegisterPanel({ types, onRegistered }: { types: ConnectorType[]; onRegistered: (id: string) => void }) {
  const configurable = types.filter((t) => t.configurable_via_api);
  const [type, setType] = useState(configurable[0]?.key ?? "blackbox_http");
  const current = types.find((t) => t.key === type);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [definition, setDefinition] = useState(() => JSON.stringify(templateFor(type, current?.registered_factories ?? []), null, 2));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const validate = useValidateConnector();
  const register = useRegisterApplication();

  function onType(next: string) {
    setType(next);
    setDefinition(JSON.stringify(templateFor(next, types.find((t) => t.key === next)?.registered_factories ?? []), null, 2));
    validate.reset();
    register.reset();
  }

  function parsed(): Record<string, unknown> | null {
    const p = parseSpecJson(definition);
    if (!p.ok) {
      setErrors({ definition: p.error });
      return null;
    }
    const secrets = inlineSecretPaths(p.spec).filter((s) => !s.endsWith("secret_ref"));
    if (secrets.length > 0) {
      setErrors({ definition: `Inline credentials are refused (${secrets.join(", ")}). Reference an environment variable instead, e.g. "secret_ref": "env:RAG_API_KEY".` });
      return null;
    }
    return p.spec;
  }

  function onValidate() {
    setErrors({});
    const spec = parsed();
    if (spec) validate.mutate({ type, spec });
  }

  function onRegister(e: FormEvent) {
    e.preventDefault();
    const nameError = name.trim() === "" ? "Name is required." : null;
    const spec = parsed();
    if (nameError) setErrors((cur) => ({ ...cur, name: nameError }));
    else setErrors((cur) => ({ ...cur, name: "" }));
    if (nameError || !spec) return;
    register.mutate({ name: name.trim(), type, description: description.trim(), spec }, { onSuccess: (app) => onRegistered(app.id) });
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Register an application</CardTitle>
        <CardDescription>
          Describe an existing RAG application declaratively. RAGOptima validates the definition, then you can test it. Secrets are referenced by name (<code>env:NAME</code>), never entered here.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={onRegister} noValidate className="grid gap-4" aria-label="Register application">
          <div className="grid gap-4 md:grid-cols-3">
            <Field id="reg-type" label="Type" hint={current ? `${current.description}${current.available ? "" : ` Unavailable: ${current.unavailable_reason ?? "extra not installed"}.`}` : undefined}>
              {(a) => (
                <Select {...a} value={type} onChange={(e) => onType(e.target.value)}>
                  {configurable.map((t) => (
                    <option key={t.key} value={t.key}>
                      {t.display_name}
                      {t.available ? "" : " (unavailable)"}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field id="reg-name" label="Name" error={errors.name || null}>
              {(a) => <Input {...a} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoComplete="off" />}
            </Field>
            <Field id="reg-desc" label="Description">
              {(a) => <Input {...a} value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} />}
            </Field>
          </div>
          <Field id="reg-def" label="Definition (JSON)" hint="The connector spec: base URL, request/response paths, auth reference, parameter mappings. See docs/CONNECTORS.md." error={errors.definition || null}>
            {(a) => <Textarea {...a} rows={14} value={definition} onChange={(e) => setDefinition(e.target.value)} spellCheck={false} />}
          </Field>
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="secondary" onClick={onValidate} disabled={validate.isPending}>
              {validate.isPending ? "Validating…" : "Validate definition"}
            </Button>
            <Button type="submit" disabled={register.isPending}>
              {register.isPending ? "Registering…" : "Register application"}
            </Button>
          </div>
          <div aria-live="polite" className="flex flex-col gap-2">
            {validate.isError ? <ErrorState error={validate.error} title="The definition is not valid" /> : null}
            {validate.data ? (
              <Callout tone={validate.data.valid ? "success" : "danger"} title={validate.data.valid ? "Definition is valid" : "Definition has problems"}>
                {validate.data.capabilities.supported_parameters.length} supported parameters ({validate.data.capabilities.requires_reindex.length} need re-indexing).
                {validate.data.warnings.length > 0 ? (
                  <ul className="mt-1 list-disc pl-5">
                    {validate.data.warnings.map((w) => (
                      <li key={w}>{w}</li>
                    ))}
                  </ul>
                ) : null}
              </Callout>
            ) : null}
            {register.isError ? <ErrorState error={register.error} title="Could not register the application" /> : null}
            {register.data ? (
              <Callout tone="success" title={`Registered “${register.data.name}”`}>
                Version {register.data.version}. It is selected above: test the connection next.
              </Callout>
            ) : null}
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

// ----------------------------------------------------------------------------- screen
export function ApplicationsScreen() {
  const health = useHealth();
  const caps = useCapabilities();
  const params = useParameters();
  const apps = useApplications();
  const types = useConnectorTypes();
  const [selected, setSelected] = useState<string | null>(null);

  const items = useMemo(() => apps.data?.items ?? [], [apps.data]);
  // default selection (derived, not an effect): the explicit choice, else the first registered app, else the built-in one
  const current = items.find((a) => a.id === selected) ?? items.find((a) => !a.builtin) ?? items[0] ?? null;

  return (
    <>
      <PageHeader
        title="Applications"
        description="Register RAG applications, test their connection, inspect what can be tuned on them and preview the exact request RAGOptima would send."
        actions={
          <Button
            variant="outline"
            onClick={() => {
              void health.refetch();
              void caps.refetch();
              void apps.refetch();
            }}
          >
            <RefreshCw aria-hidden /> Re-check backend
          </Button>
        }
      />

      <div className="grid gap-6">
        <Card>
          <CardHeader>
            <CardTitle>Registered applications</CardTitle>
            <CardDescription>The built-in simulated application plus every application registered on this backend. Select one to test it.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <QueryBoundary
              query={apps}
              loadingLabel="Loading applications"
              missing={{
                id: "register-app",
                label: "Register an application",
                reason: "This backend has no /api/applications endpoint (it predates the catalog API), so applications cannot be registered or tested from here. The backend's default application is still shown below.",
              }}
            >
              {(page) => (
                <ul className="grid gap-2 md:grid-cols-2" aria-label="Applications">
                  {page.items.map((a) => {
                    const t = lastTest(a);
                    return (
                      <li key={a.id}>
                        <button
                          type="button"
                          aria-pressed={a.id === current?.id}
                          onClick={() => setSelected(a.id)}
                          className="flex min-h-11 w-full flex-col items-start gap-1 rounded-lg border bg-card p-3 text-left hover:bg-muted aria-pressed:border-primary aria-pressed:ring-2 aria-pressed:ring-primary"
                        >
                          <span className="font-semibold">{a.name}</span>
                          <span className="flex flex-wrap gap-1.5">
                            <Badge variant="outline">{a.type}</Badge>
                            {a.builtin ? <Badge>built-in</Badge> : null}
                            <Badge variant={t.variant}>{t.label}</Badge>
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </QueryBoundary>
          </CardContent>
        </Card>

        {current ? <ApplicationDetail app={current} onDeleted={() => setSelected(null)} /> : null}

        {types.isPending && apps.data ? <LoadingState label="Loading connector types" rows={2} /> : null}
        {types.data ? (
          <>
            <RegisterPanel key={types.data.items.map((t) => t.key).join()} types={types.data.items} onRegistered={setSelected} />
            <Callout title="Egress policy (server configuration)">
              {types.data.egress_policy.allow_insecure_http ? "Plain http:// targets are allowed" : "Only https:// targets are allowed"};{" "}
              {types.data.egress_policy.allow_private_networks ? "private/loopback networks are reachable" : "private and loopback networks are blocked"};{" "}
              {types.data.egress_policy.allow_list_active ? "an allow-list of hosts is active" : "no host allow-list is configured"}. {types.data.note}
            </Callout>
          </>
        ) : null}
        {types.isError && !apps.isError ? <ErrorState error={types.error} /> : null}

        <Card>
          <CardHeader>
            <CardTitle>Backend&apos;s default application</CardTitle>
            <CardDescription>The application wired to this backend at start (GET /health and /api/application/capabilities). Optimization studies still run against it.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <QueryBoundary query={health} loadingLabel="Checking application">
              {(h) => (
                <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
                  <Stat label="Adapter health" value={h.adapter.healthy ? "Healthy" : "Unhealthy"} hint={h.adapter.detail} />
                  <Stat label="Mode" value={h.adapter.simulated ? "Simulated" : "Live"} hint={h.adapter.simulated ? "Synthetic legal RAG; no real LLM or vector DB" : "Measured on a live system"} />
                  <Stat label="Backend version" value={`v${h.version}`} hint={`database ${h.database}`} />
                  <Stat label="API base URL" value={<span className="font-mono text-base">{API_URL}</span>} hint="NEXT_PUBLIC_API_URL" />
                </dl>
              )}
            </QueryBoundary>
            <QueryBoundary query={caps} loadingLabel="Loading capabilities">
              {(c) => (
                <div className="grid gap-5 md:grid-cols-2">
                  <section aria-labelledby="supported-h">
                    <h3 id="supported-h" className="mb-2 text-sm font-semibold">
                      Supported parameters ({c.supported_parameters.length})
                    </h3>
                    <BadgeList items={c.supported_parameters} empty="None." variant="primary" />
                  </section>
                  <section aria-labelledby="reindex-h">
                    <h3 id="reindex-h" className="mb-2 text-sm font-semibold">
                      Require re-indexing when changed
                    </h3>
                    <BadgeList items={c.requires_reindex} empty="None." />
                  </section>
                  <div>
                    <h3 className="mb-2 text-sm font-semibold">Retrieval methods</h3>
                    <BadgeList items={c.retrieval_methods} empty="None declared." />
                  </div>
                  <div>
                    <h3 className="mb-2 text-sm font-semibold">Embedding / generation providers</h3>
                    <BadgeList items={[...c.embedding_providers, ...c.generation_providers]} empty="None declared." />
                  </div>
                  <details className="md:col-span-2">
                    <summary className="inline-flex min-h-11 cursor-pointer items-center text-sm font-semibold text-primary underline underline-offset-4">Unsupported parameters ({c.unsupported_parameters.length})</summary>
                    <div className="mt-2">
                      <BadgeList items={c.unsupported_parameters} empty="None." variant="warning" />
                    </div>
                  </details>
                </div>
              )}
            </QueryBoundary>
            {params.data && caps.data ? (
              <Callout title="Registry vs. application">
                The registry defines {params.data.length} parameters; the default application supports {caps.data.supported_parameters.filter((p) => params.data.some((d) => d.id === p)).length} of them. The Configuration Studio and Experiment Builder only offer registry parameters.
              </Callout>
            ) : null}
          </CardContent>
        </Card>
      </div>
    </>
  );
}
