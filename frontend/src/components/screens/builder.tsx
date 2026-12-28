"use client";

import { Plus, Rocket, Server, Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useMemo, useRef, useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/form";
import { SavedSpacePicker, TargetCard, targetSummary } from "@/components/screens/builder-target";
import { Callout, ErrorState, LoadingState, NotSupported, PageHeader, describeError } from "@/components/state";
import { isMissingEndpoint } from "@/lib/api/errors";
import { useCapabilities, useParameters, useEvaluations } from "@/lib/api/hooks";
import { useApplicationCapabilities, useDeleteSearchSpace, useSaveSearchSpace, useSearchSpaces, useValidateSearchSpace } from "@/lib/api/hooks-catalog";
import { useSubmitJob } from "@/lib/api/hooks-platform";
import { useRun } from "@/lib/api/run-context";
import { ALGORITHMS, MAX_API_TRIALS, MAX_JOB_TRIALS, MODES, type Algorithm, type JobRequest, type Parameter } from "@/lib/api/schemas";
import { buildJobRequest, buildSearchSpace, buildStartRequest, formFromSearchSpace, initialForm, type BuilderForm, type FormErrors, type ParamSelection } from "@/lib/builder";
import { DEMO_REQUEST } from "@/lib/demo";
import { metricMeta, titleCase } from "@/lib/format";
import { demoStore } from "@/lib/stores";

const ALGO_HELP: Record<Algorithm, string> = {
  random: "Uniform random sampling. A baseline for any smarter search.",
  grid: "Exhaustive grid over the selected parameters (guarded against explosion by the backend).",
  tpe: "Optuna TPE: Bayesian-style sampling that optimizes the weighted scalar score.",
  nsga2: "Optuna NSGA-II: true multi-objective Pareto search. Needs ≥ 2 custom objectives; no scalarization.",
};

const MODE_HELP: Record<string, string> = {
  quality_first: "Correctness, faithfulness and hallucination dominate; latency and cost only break ties.",
  cost_efficiency: "Cost and latency dominate, guarded by a minimum answer-correctness constraint.",
  balanced: "Quality and efficiency metrics carry comparable weight.",
  custom: "Define your own objectives (and optional constraints).",
};

function emptySelection(p: Parameter): ParamSelection {
  return { enabled: false, min: p.minimum !== null ? String(p.minimum) : "", max: p.maximum !== null ? String(p.maximum) : "", choices: [] };
}

function ObjectivesEditor({ form, setForm, errors, metricIds }: { form: BuilderForm; setForm: (f: BuilderForm) => void; errors: FormErrors; metricIds: string[] }) {
  const upd = (i: number, patch: Partial<BuilderForm["objectives"][number]>) => setForm({ ...form, objectives: form.objectives.map((o, j) => (j === i ? { ...o, ...patch } : o)) });
  const updC = (i: number, patch: Partial<BuilderForm["constraints"][number]>) => setForm({ ...form, constraints: form.constraints.map((o, j) => (j === i ? { ...o, ...patch } : o)) });
  return (
    <div className="flex flex-col gap-4">
      {errors.objectives ? <p role="alert" className="text-sm font-medium text-destructive">{errors.objectives}</p> : null}
      <fieldset className="flex flex-col gap-3">
        <legend className="mb-1 text-sm font-semibold">Objectives</legend>
        {form.objectives.map((o, i) => (
          <div key={i} className="grid gap-3 rounded-lg border p-3 sm:grid-cols-2 lg:grid-cols-[2fr_1fr_1fr_1fr_1fr_auto] lg:items-end">
            <Field id={`obj-${i}-metric`} label="Metric" error={errors[`objectives.${i}.metric`]}>
              {(a) => (
                <Select {...a} value={o.metric} onChange={(e) => upd(i, { metric: e.target.value })}>
                  <option value="">Choose…</option>
                  {metricIds.map((m) => (
                    <option key={m} value={m}>
                      {metricMeta(m).label} ({m})
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field id={`obj-${i}-dir`} label="Direction">
              {(a) => (
                <Select {...a} value={o.direction} onChange={(e) => upd(i, { direction: e.target.value as "maximize" | "minimize" })}>
                  <option value="maximize">maximize</option>
                  <option value="minimize">minimize</option>
                </Select>
              )}
            </Field>
            <Field id={`obj-${i}-lower`} label="Lower bound" error={errors[`objectives.${i}.lower`]}>
              {(a) => <Input {...a} inputMode="decimal" value={o.lower} onChange={(e) => upd(i, { lower: e.target.value })} />}
            </Field>
            <Field id={`obj-${i}-upper`} label="Upper bound" error={errors[`objectives.${i}.upper`]}>
              {(a) => <Input {...a} inputMode="decimal" value={o.upper} onChange={(e) => upd(i, { upper: e.target.value })} />}
            </Field>
            <Field id={`obj-${i}-weight`} label="Weight" error={errors[`objectives.${i}.weight`]}>
              {(a) => <Input {...a} inputMode="decimal" value={o.weight} onChange={(e) => upd(i, { weight: e.target.value })} />}
            </Field>
            <Button variant="outline" size="icon" aria-label={`Remove objective ${i + 1}`} onClick={() => setForm({ ...form, objectives: form.objectives.filter((_, j) => j !== i) })}>
              <Trash2 aria-hidden />
            </Button>
          </div>
        ))}
        <div>
          <Button variant="secondary" onClick={() => setForm({ ...form, objectives: [...form.objectives, { metric: "", direction: "maximize", lower: "0", upper: "1", weight: "1" }] })}>
            <Plus aria-hidden /> Add objective
          </Button>
        </div>
      </fieldset>
      <fieldset className="flex flex-col gap-3">
        <legend className="mb-1 text-sm font-semibold">Constraints (optional)</legend>
        {form.constraints.map((c, i) => (
          <div key={i} className="grid gap-3 rounded-lg border p-3 sm:grid-cols-3 lg:grid-cols-[2fr_1fr_1fr_auto] lg:items-end">
            <Field id={`con-${i}-metric`} label="Metric" error={errors[`constraints.${i}.metric`]}>
              {(a) => (
                <Select {...a} value={c.metric} onChange={(e) => updC(i, { metric: e.target.value })}>
                  <option value="">Choose…</option>
                  {metricIds.map((m) => (
                    <option key={m} value={m}>
                      {metricMeta(m).label} ({m})
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field id={`con-${i}-op`} label="Operator">
              {(a) => (
                <Select {...a} value={c.op} onChange={(e) => updC(i, { op: e.target.value as typeof c.op })}>
                  {["<=", "<", ">=", ">"].map((o) => (
                    <option key={o} value={o}>
                      {o}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field id={`con-${i}-threshold`} label="Threshold" error={errors[`constraints.${i}.threshold`]}>
              {(a) => <Input {...a} inputMode="decimal" value={c.threshold} onChange={(e) => updC(i, { threshold: e.target.value })} />}
            </Field>
            <Button variant="outline" size="icon" aria-label={`Remove constraint ${i + 1}`} onClick={() => setForm({ ...form, constraints: form.constraints.filter((_, j) => j !== i) })}>
              <Trash2 aria-hidden />
            </Button>
          </div>
        ))}
        <div>
          <Button variant="secondary" onClick={() => setForm({ ...form, constraints: [...form.constraints, { metric: "", op: ">=", threshold: "" }] })}>
            <Plus aria-hidden /> Add constraint
          </Button>
        </div>
      </fieldset>
    </div>
  );
}

function SearchSpaceEditor({ form, setForm, errors, params, supported }: { form: BuilderForm; setForm: (f: BuilderForm) => void; errors: FormErrors; params: Parameter[]; supported: Set<string> | null }) {
  const sel = (p: Parameter): ParamSelection => form.params[p.id] ?? emptySelection(p);
  const patch = (p: Parameter, next: Partial<ParamSelection>) => setForm({ ...form, params: { ...form.params, [p.id]: { ...sel(p), ...next } } });
  return (
    <div className="flex flex-col gap-3">
      {errors.search_space ? <p role="alert" className="text-sm font-medium text-destructive">{errors.search_space}</p> : null}
      {params
        .filter((p) => p.tunable)
        .map((p) => {
          const s = sel(p);
          const ok = !supported || supported.has(p.id);
          return (
            <div key={p.id} className="rounded-lg border p-3">
              <label className="flex min-h-11 items-center gap-3 text-sm font-medium">
                <input type="checkbox" className="size-5 accent-[var(--primary)]" checked={s.enabled} disabled={!ok} onChange={(e) => patch(p, { enabled: e.target.checked })} />
                <span>
                  {p.display_name} <code className="font-mono text-xs text-muted-foreground">{p.id}</code>
                </span>
                {!ok ? <Badge variant="destructive">unsupported</Badge> : null}
              </label>
              {s.enabled ? (
                <div className="mt-2 grid gap-3 sm:grid-cols-2">
                  {p.type === "int" || p.type === "float" ? (
                    <>
                      <Field id={`ss-${p.id}-min`} label={`Minimum (registry ${p.minimum})`}>
                        {(a) => <Input {...a} inputMode="decimal" value={s.min} onChange={(e) => patch(p, { min: e.target.value })} />}
                      </Field>
                      <Field id={`ss-${p.id}-max`} label={`Maximum (registry ${p.maximum})`}>
                        {(a) => <Input {...a} inputMode="decimal" value={s.max} onChange={(e) => patch(p, { max: e.target.value })} />}
                      </Field>
                    </>
                  ) : (
                    <fieldset className="sm:col-span-2">
                      <legend className="mb-1 text-xs text-muted-foreground">Candidate values (none selected = all)</legend>
                      <div className="flex flex-wrap gap-2">
                        {(p.type === "bool" ? [false, true] : (p.choices ?? [])).map((c) => {
                          const key = String(c);
                          const on = s.choices.includes(key);
                          return (
                            <label key={key} className="flex min-h-11 items-center gap-2 rounded-lg border px-3 text-sm">
                              <input type="checkbox" className="size-5 accent-[var(--primary)]" checked={on} onChange={(e) => patch(p, { choices: e.target.checked ? [...s.choices, key] : s.choices.filter((x) => x !== key) })} />
                              {key}
                            </label>
                          );
                        })}
                      </div>
                    </fieldset>
                  )}
                </div>
              ) : null}
              {errors[`params.${p.id}`] ? <p role="alert" className="mt-1 text-xs font-medium text-destructive">{errors[`params.${p.id}`]}</p> : null}
            </div>
          );
        })}
    </div>
  );
}

function SavedSearchSpaces({ form, setForm, params, supported }: { form: BuilderForm; setForm: (f: BuilderForm) => void; params: Parameter[]; supported: Set<string> | null }) {
  const list = useSearchSpaces();
  const validate = useValidateSearchSpace();
  const save = useSaveSearchSpace();
  const del = useDeleteSearchSpace();
  const [pick, setPick] = useState("");
  const [name, setName] = useState("");
  const [formErrors, setFormErrors] = useState<FormErrors>({});
  const items = useMemo(() => list.data?.items ?? [], [list.data]);
  const picked = items.find((s) => s.id === pick) ?? null;

  if (list.isPending) return <LoadingState label="Loading saved search spaces" rows={1} />;
  if (list.isError) {
    return (
      <NotSupported
        id="b-spaces"
        label="Saved search spaces"
        reason={isMissingEndpoint(list.error) ? "This backend has no /api/search-spaces endpoint (it predates the catalog API), so search spaces cannot be saved or loaded." : `Saved search spaces could not be loaded: ${describeError(list.error).message}`}
      />
    );
  }

  function current() {
    if (form.searchSpace !== "custom") {
      setFormErrors({ search_space: "Set “Search space” to Custom selection and choose parameters first." });
      return null;
    }
    const built = buildSearchSpace(form, params, supported ? [...supported] : null);
    if (!built.ok) {
      setFormErrors(built.errors);
      return null;
    }
    setFormErrors({});
    return built.space;
  }

  return (
    <section aria-labelledby="spaces-h" className="flex flex-col gap-3 rounded-lg border p-3">
      <h3 id="spaces-h" className="text-sm font-semibold">
        Saved search spaces
      </h3>
      <div className="grid gap-3 sm:grid-cols-[1fr_auto_auto] sm:items-end">
        <Field id="ss-pick" label="Load a saved search space" hint={picked ? `${picked.description || "No description"} · v${picked.current_version}` : `${items.length} saved`}>
          {(a) => (
            <Select {...a} value={pick} onChange={(e) => setPick(e.target.value)}>
              <option value="">Choose…</option>
              {items.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name} · v{s.current_version}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Button variant="outline" disabled={!picked} onClick={() => picked && setForm(formFromSearchSpace(form, picked.definition, params))}>
          Load into builder
        </Button>
        <Button
          variant="outline"
          disabled={!picked || del.isPending}
          aria-label="Delete the selected search space"
          onClick={() => picked && del.mutate(picked.id, { onSuccess: () => setPick("") })}
        >
          <Trash2 aria-hidden /> Delete
        </Button>
      </div>
      {del.isError ? <ErrorState error={del.error} /> : null}
      <div className="grid gap-3 sm:grid-cols-[1fr_auto_auto] sm:items-end">
        <Field id="ss-name" label="Save the current selection as" error={formErrors.search_space ?? Object.values(formErrors).find((e) => e) ?? null}>
          {(a) => (
            <Input
              {...a}
              value={name}
              maxLength={200}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") e.preventDefault(); // inside the study form: Enter must not start a study
              }}
              placeholder="narrow-topk"
              autoComplete="off"
            />
          )}
        </Field>
        <Button
          variant="secondary"
          disabled={validate.isPending}
          onClick={() => {
            const space = current();
            if (space) validate.mutate({ definition: space });
          }}
        >
          Validate
        </Button>
        <Button
          disabled={save.isPending}
          onClick={() => {
            const space = current();
            if (!space) return;
            if (name.trim() === "") return setFormErrors({ name: "Name the search space to save it." });
            save.mutate({ name: name.trim(), description: "", application_id: null, definition: space, note: "" }, { onSuccess: (s) => setPick(s.id) });
          }}
        >
          Save search space
        </Button>
      </div>
      <div aria-live="polite" className="flex flex-col gap-2">
        {validate.isError ? <ErrorState error={validate.error} /> : null}
        {validate.data ? (
          <Callout tone={validate.data.valid ? "success" : "danger"} title={validate.data.valid ? "Search space is valid" : "Search space has problems"}>
            {validate.data.dimensions} dimensions
            {validate.data.estimated_grid_size !== null ? ` · grid of ${validate.data.estimated_grid_size} points` : ""}
            {validate.data.reindex_parameters.length > 0 ? ` · re-index: ${validate.data.reindex_parameters.join(", ")}` : ""}.
            {[...validate.data.errors, ...validate.data.warnings, ...(validate.data.grid_note ? [validate.data.grid_note] : [])].map((m) => (
              <span key={m} className="block">
                {m}
              </span>
            ))}
          </Callout>
        ) : null}
        {save.isError ? <ErrorState error={save.error} title="The search space was not saved" /> : null}
        {save.data ? <Callout tone="success" title={`Saved “${save.data.name}” v${save.data.current_version}`}>It can now be loaded above.</Callout> : null}
      </div>
    </section>
  );
}

export function BuilderScreen() {
  const router = useRouter();
  const run = useRun();
  const demo = demoStore.use();
  const params = useParameters();
  const caps = useCapabilities();
  const baselineEvals = useEvaluations({ kind: "baseline", limit: 1 });
  const [form, setForm] = useState<BuilderForm>(initialForm);
  const [errors, setErrors] = useState<FormErrors>({});
  const submitJob = useSubmitJob();
  const attempt = useRef<{ sig: string; key: string } | null>(null);

  // Metric ids offered for objectives: the keys the backend reports in a real evaluation, with a short fallback
  // list (the ids of the backend's own presets) until one exists.
  const metricIds = useMemo(() => {
    const m = baselineEvals.data?.items[0]?.metrics;
    const keys = m ? Object.entries(m).filter(([, v]) => v !== null).map(([k]) => k) : [];
    return keys.length > 0 ? keys : ["answer_correctness", "faithfulness", "hallucination_rate", "p95_latency_ms", "cost_per_query"];
  }, [baselineEvals.data]);
  // Parameters the chosen application can tune: its own discovered capabilities, else the default application's.
  const appCaps = useApplicationCapabilities(form.target.applicationId || null, false);
  const supportedList: string[] | null = form.target.applicationId ? (appCaps.data ? appCaps.data.capabilities.supported_parameters : null) : (caps.data?.supported_parameters ?? null);
  const supported = supportedList ? new Set(supportedList) : null;
  const running = run.phase === "running";

  function set(f: BuilderForm) {
    setForm(f);
  }

  function onAlgorithm(a: Algorithm) {
    if (a === "nsga2") {
      setForm({
        ...form,
        algorithm: a,
        mode: "custom",
        objectives: form.objectives.length >= 2 ? form.objectives : [
          { metric: "answer_correctness", direction: "maximize", lower: "0", upper: "1", weight: "1" },
          { metric: "cost_per_query", direction: "minimize", lower: "0", upper: "0.01", weight: "1" },
        ],
      });
    } else setForm({ ...form, algorithm: a });
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (demo) {
      setErrors({});
      run.start(DEMO_REQUEST);
      router.push("/live");
      return;
    }
    const res = buildStartRequest(form, params.data ?? [], supportedList);
    if (!res.ok) {
      setErrors(res.errors);
      return;
    }
    setErrors({});
    run.start(res.request);
    router.push("/live");
  }

  /** Background job (POST /api/jobs/optimization). Retrying the same request reuses its Idempotency-Key. */
  function submitBackground() {
    let request: JobRequest;
    if (demo) {
      request = DEMO_REQUEST as JobRequest;
      setErrors({});
    } else {
      const res = buildJobRequest(form, params.data ?? [], supportedList);
      if (!res.ok) {
        setErrors(res.errors);
        return;
      }
      setErrors({});
      request = res.request;
    }
    const sig = JSON.stringify(request);
    if (attempt.current?.sig !== sig) attempt.current = { sig, key: globalThis.crypto?.randomUUID?.() ?? `ui-${Date.now()}-${Math.random().toString(36).slice(2)}` };
    submitJob.mutate(
      { body: request, idempotencyKey: attempt.current.key },
      {
        onSuccess: (job) => {
          attempt.current = null;
          router.push(`/live?job=${encodeURIComponent(job.id)}`);
        },
      },
    );
  }

  if (params.isPending) return (<><PageHeader title="Experiment Builder" /><LoadingState label="Loading parameter registry" rows={4} /></>);
  if (params.isError) return (<><PageHeader title="Experiment Builder" /><ErrorState error={params.error} onRetry={() => void params.refetch()} /></>);

  const ro = demo;
  return (
    <>
      <PageHeader title="Experiment Builder" description="Define what to optimize, what it runs against, where to search and how much to spend. Run now (POST /api/optimization/start) or in the background (POST /api/jobs/optimization)." />
      {demo ? (
        <Callout tone="info" title="Demo mode pins the inputs" className="mb-5">
          Starting uses the fixed request: <code className="font-mono">{JSON.stringify({ algorithm: DEMO_REQUEST.algorithm, mode: DEMO_REQUEST.mode, max_trials: DEMO_REQUEST.max_trials, seed: DEMO_REQUEST.seed })}</code>. Turn demo mode off to edit.
        </Callout>
      ) : null}
      <form onSubmit={submit} noValidate className="grid gap-6" aria-label="Experiment definition">
        <Card>
          <CardHeader>
            <CardTitle>1 · Algorithm</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4 md:grid-cols-3">
            <Field id="b-name" label="Study name" error={errors.name}>
              {(a) => <Input {...a} value={demo ? DEMO_REQUEST.name : form.name} disabled={ro} onChange={(e) => set({ ...form, name: e.target.value })} />}
            </Field>
            <Field id="b-algo" label="Search algorithm" hint={ALGO_HELP[demo ? DEMO_REQUEST.algorithm : form.algorithm]}>
              {(a) => (
                <Select {...a} value={demo ? DEMO_REQUEST.algorithm : form.algorithm} disabled={ro} onChange={(e) => onAlgorithm(e.target.value as Algorithm)}>
                  {ALGORITHMS.map((x) => (
                    <option key={x} value={x}>
                      {x === "tpe" ? "TPE (Optuna)" : x === "nsga2" ? "NSGA-II (Optuna)" : titleCase(x)}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field id="b-seed" label="Seed" hint="Same seed + same request reproduces the same study." error={errors.seed}>
              {(a) => <Input {...a} inputMode="numeric" value={demo ? String(DEMO_REQUEST.seed) : form.seed} disabled={ro} onChange={(e) => set({ ...form, seed: e.target.value })} />}
            </Field>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>2 · Objectives</CardTitle>
            <CardDescription>What “better” means. Presets are defined by the backend; custom objectives are min-max normalized by the bounds you set.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <Field id="b-mode" label="Optimization mode" hint={MODE_HELP[demo ? (DEMO_REQUEST.mode ?? "custom") : form.mode]} error={errors.mode}>
              {(a) => (
                <Select {...a} value={demo ? (DEMO_REQUEST.mode ?? "custom") : form.mode} disabled={ro || form.algorithm === "nsga2"} onChange={(e) => set({ ...form, mode: e.target.value as BuilderForm["mode"] })}>
                  {MODES.map((m) => (
                    <option key={m} value={m}>
                      {titleCase(m)}
                    </option>
                  ))}
                  <option value="custom">Custom objectives</option>
                </Select>
              )}
            </Field>
            {!demo && form.mode === "custom" ? <ObjectivesEditor form={form} setForm={set} errors={errors} metricIds={metricIds} /> : null}
          </CardContent>
        </Card>

        <TargetCard form={form} setForm={set} errors={errors} demo={demo} />

        <Card>
          <CardHeader>
            <CardTitle>4 · Search space</CardTitle>
            <CardDescription>Which parameters the optimizer may change. Unsupported parameters are rejected before any spend.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <Field id="b-space" label="Search space" error={form.searchSpace === "demo" && !demo ? errors.search_space : undefined} hint={form.searchSpace === "demo" || demo ? "The backend's built-in legal-RAG search space (12 parameters with narrowed ranges)." : form.searchSpace === "saved" ? "A saved search space of your tenant, pinned to an immutable version." : "Pick parameters and optionally narrow their ranges."}>
              {(a) => (
                <Select {...a} value={demo ? "demo" : form.searchSpace} disabled={ro} onChange={(e) => set({ ...form, searchSpace: e.target.value as BuilderForm["searchSpace"] })}>
                  <option value="demo">Built-in demo search space</option>
                  <option value="custom">Custom selection</option>
                  <option value="saved">Saved search space (registered)</option>
                </Select>
              )}
            </Field>
            {!demo && form.searchSpace === "saved" ? <SavedSpacePicker form={form} setForm={set} errors={errors} /> : null}
            {!demo ? <SavedSearchSpaces form={form} setForm={set} params={params.data} supported={supported} /> : null}
            {!demo && form.searchSpace === "custom" ? (
              <>
                {form.algorithm === "grid" ? (
                  <Field id="b-grid" label="Grid points per numeric parameter" error={errors.grid_points}>
                    {(a) => <Input {...a} inputMode="numeric" value={form.gridPoints} onChange={(e) => set({ ...form, gridPoints: e.target.value })} />}
                  </Field>
                ) : null}
                <SearchSpaceEditor form={form} setForm={set} errors={errors} params={params.data} supported={supported} />
              </>
            ) : null}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>5 · Budget</CardTitle>
            <CardDescription>At least one hard limit is required: loops are never unbounded.</CardDescription>
          </CardHeader>
          <CardContent className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            <Field id="b-trials" label="Max trials" hint={`1–${MAX_API_TRIALS} when run now; up to ${MAX_JOB_TRIALS} in the background`} error={errors.max_trials}>
              {(a) => <Input {...a} inputMode="numeric" value={demo ? String(DEMO_REQUEST.max_trials) : form.maxTrials} disabled={ro} onChange={(e) => set({ ...form, maxTrials: e.target.value })} />}
            </Field>
            <Field id="b-seconds" label="Max seconds" hint="Optional, ≤ 3600 (≤ 604800 in the background)" error={errors.max_seconds}>
              {(a) => <Input {...a} inputMode="decimal" placeholder="No limit" value={demo ? "" : form.maxSeconds} disabled={ro} onChange={(e) => set({ ...form, maxSeconds: e.target.value })} />}
            </Field>
            <Field id="b-cost" label="Max cost (USD)" hint="Optional; includes baseline spend" error={errors.max_cost}>
              {(a) => <Input {...a} inputMode="decimal" placeholder="No limit" value={demo ? "" : form.maxCost} disabled={ro} onChange={(e) => set({ ...form, maxCost: e.target.value })} />}
            </Field>
            <Field id="b-patience" label="Patience" hint="Optional: stop after N trials without improvement" error={errors.patience}>
              {(a) => <Input {...a} inputMode="numeric" placeholder="Off" value={demo ? "" : form.patience} disabled={ro} onChange={(e) => set({ ...form, patience: e.target.value })} />}
            </Field>
            <Field id="b-topn" label="Validation shortlist size" hint="Top-N trials re-evaluated on validation (1–10)" error={errors.top_n}>
              {(a) => <Input {...a} inputMode="numeric" value={demo ? String(DEMO_REQUEST.top_n_for_validation) : form.topN} disabled={ro} onChange={(e) => set({ ...form, topN: e.target.value })} />}
            </Field>
          </CardContent>
        </Card>

        {Object.keys(errors).length > 0 ? (
          <div role="alert" className="rounded-lg border border-destructive/40 bg-card p-3 text-sm text-destructive">
            Fix {Object.keys(errors).length} field{Object.keys(errors).length === 1 ? "" : "s"} marked above before starting.
          </div>
        ) : null}

        <p className="text-sm" data-testid="target-summary">
          <strong>Runs against:</strong> {demo ? "built-in demo application · built-in demo dataset · built-in demo search space" : targetSummary(form)}
        </p>

        <div className="flex flex-col gap-4 sm:flex-row sm:flex-wrap sm:items-start">
          <div className="flex flex-col gap-2">
            <Button type="submit" disabled={running}>
              <Rocket aria-hidden /> {running ? "A study is already running…" : "Start optimization"}
            </Button>
            <p className="max-w-md text-xs text-muted-foreground">Runs now through POST /api/optimization/start: synchronous, one at a time, up to {MAX_API_TRIALS} trials. Progress is shown on the Live Optimization screen.</p>
          </div>
          <div className="flex flex-col gap-2">
            <Button type="button" variant="secondary" onClick={submitBackground} disabled={submitJob.isPending}>
              <Server aria-hidden /> {submitJob.isPending ? "Submitting…" : "Run in background"}
            </Button>
            <p className="max-w-md text-xs text-muted-foreground">Queues a job (POST /api/jobs/optimization, up to {MAX_JOB_TRIALS} trials) that you can pause, resume or cancel on the Live screen. Retrying the same request is idempotent.</p>
          </div>
          <NotSupported id="b-schedule" label="Recurring schedule" reason="The backend has no scheduler endpoint: jobs run once, when submitted. Use an external scheduler (cron, CI) to call POST /api/jobs/optimization with an Idempotency-Key per run." />
        </div>
        {submitJob.isError ? <ErrorState error={submitJob.error} title="The background job was not submitted" /> : null}
      </form>
    </>
  );
}
