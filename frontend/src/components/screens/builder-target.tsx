"use client";

import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/form";
import { Callout, ErrorState, LoadingState, NotSupported } from "@/components/state";
import { isMissingEndpoint } from "@/lib/api/errors";
import {
  useApplicationCapabilities,
  useApplications,
  useDatasets,
  useDatasetStatistics,
  useDatasetVersions,
  useSearchSpaces,
  useSearchSpaceVersions,
} from "@/lib/api/hooks-catalog";
import { lastTest } from "@/lib/applications";
import { DEMO_APPLICATION_ID, type BuilderForm, type FormErrors, type TargetForm } from "@/lib/builder";
import { fmtNumber, shortId } from "@/lib/format";

const REQUIRED_PARTITIONS = ["train", "validation", "holdout"] as const;

/** Why versions are pinned, in one place so the wording is identical wherever it is shown. */
export const PINNING_EXPLANATION =
  "Versions are immutable. A study records the exact dataset and search-space versions (and their content hashes) it ran on, so editing a record later creates a new version and never changes a finished study. A background job pins the versions when it is submitted, so edits made while it waits in the queue do not affect it. Choose “current version” to let the backend pick the latest one at submit time; it still pins it.";

const hashOf = (h: string) => `${h.slice(0, 10)}…`;

/** Short, human summary of what a request will target (shown above the submit buttons). */
export function targetSummary(form: BuilderForm): string {
  const t = form.target;
  const parts: string[] = [];
  parts.push(t.applicationId ? `application ${shortId(t.applicationId, 8)}` : "built-in demo application");
  parts.push(t.datasetId ? `dataset ${shortId(t.datasetId, 8)} ${t.datasetVersion ? `v${t.datasetVersion}` : "(current version)"}` : "built-in demo dataset");
  if (form.searchSpace === "saved" && t.searchSpaceId) parts.push(`saved search space ${shortId(t.searchSpaceId, 8)} ${t.searchSpaceVersion ? `v${t.searchSpaceVersion}` : "(current version)"}`);
  else parts.push(form.searchSpace === "custom" ? "custom search space (inline)" : "built-in demo search space");
  return parts.join(" · ");
}

/** Changing the application can make a chosen saved search space invalid: drop it (and say so). */
export function withApplication(form: BuilderForm, applicationId: string): { form: BuilderForm; dropped: boolean; switched: boolean } {
  const t = form.target;
  const linked = t.searchSpaceApplicationId;
  const incompatible = !!t.searchSpaceId && !!linked && linked !== (applicationId || DEMO_APPLICATION_ID);
  const target: TargetForm = incompatible ? { ...t, applicationId, searchSpaceId: "", searchSpaceVersion: "", searchSpaceApplicationId: null } : { ...t, applicationId };
  let searchSpace = form.searchSpace;
  if (incompatible && searchSpace === "saved") searchSpace = "demo";
  // the built-in demo space names every registry parameter; a registered application rejects the ones it does not map
  const switched = !!applicationId && searchSpace === "demo";
  if (switched) searchSpace = "custom";
  return { form: { ...form, target, searchSpace }, dropped: incompatible, switched };
}

function ApplicationDetails({ applicationId }: { applicationId: string }) {
  const apps = useApplications();
  const caps = useApplicationCapabilities(applicationId, false);
  const app = apps.data?.items.find((a) => a.id === applicationId);
  const test = app ? lastTest(app) : null;
  const c = caps.data?.capabilities;
  return (
    <div className="flex flex-col gap-2 rounded-lg border bg-muted/40 p-3 text-sm" data-testid="target-app-details">
      <div className="flex flex-wrap items-center gap-2">
        {app ? <Badge variant="outline">{app.type}</Badge> : null}
        {test ? <Badge variant={test.variant}>{test.label}</Badge> : null}
        {c ? <Badge variant="neutral">{c.simulated ? "simulated" : "live measurements"}</Badge> : null}
      </div>
      {caps.isPending ? <p className="text-muted-foreground">Reading the application&apos;s capabilities…</p> : null}
      {caps.isError ? <p className="text-muted-foreground">Capabilities unavailable: {caps.error instanceof Error ? caps.error.message : "unknown error"}</p> : null}
      {c ? (
        <p>
          Tunable on this application: <strong>{fmtNumber(c.supported_parameters.length, 0)}</strong> parameter{c.supported_parameters.length === 1 ? "" : "s"} (
          <span className="font-mono text-xs">{c.supported_parameters.join(", ") || "none"}</span>). {c.unsupported_parameters.length} registry parameter{c.unsupported_parameters.length === 1 ? " is" : "s are"} not mapped and cannot be tuned; the backend refuses a search space that names them.
        </p>
      ) : null}
      {test && test.variant !== "success" ? <p className="text-muted-foreground">Test the connection on the Applications screen first: an unreachable application is refused (502) before any trial.</p> : null}
    </div>
  );
}

function DatasetDetails({ target }: { target: TargetForm }) {
  const stats = useDatasetStatistics(target.datasetId || null, target.datasetVersion ? Number(target.datasetVersion) : null);
  if (stats.isPending) return <p className="text-sm text-muted-foreground">Checking the partitions of this version…</p>;
  if (stats.isError) return <p className="text-sm text-muted-foreground">Partitions unavailable for this version: {stats.error instanceof Error ? stats.error.message : "unknown error"}</p>;
  const empty = REQUIRED_PARTITIONS.filter((p) => !((stats.data.partitions[p] ?? 0) > 0));
  return (
    <div className="flex flex-col gap-2" data-testid="target-dataset-details">
      <p className="text-sm">
        v{stats.data.version} · {fmtNumber(stats.data.n_cases, 0)} cases · {REQUIRED_PARTITIONS.map((p) => `${p} ${fmtNumber(stats.data.partitions[p] ?? 0, 0)}`).join(" · ")} · hash <span className="font-mono text-xs">{hashOf(stats.data.content_hash)}</span>
      </p>
      {empty.length > 0 ? (
        <Callout tone="warning" title="This version cannot be used for a study">
          A study needs train, validation and holdout cases; this version has none in: {empty.join(", ")}. The backend would refuse it. Choose another version or add cases.
        </Callout>
      ) : null}
    </div>
  );
}

/** Card 3: the registered application and dataset (+ version) a study runs against. Search spaces: see `SavedSpacePicker`. */
export function TargetCard({ form, setForm, errors, demo }: { form: BuilderForm; setForm: (f: BuilderForm) => void; errors: FormErrors; demo: boolean }) {
  const apps = useApplications();
  const datasets = useDatasets();
  const [notice, setNotice] = useState<string | null>(null);
  const t = form.target;
  const versions = useDatasetVersions(t.datasetId || null);

  const header = (
    <CardHeader>
      <CardTitle>3 · Target</CardTitle>
      <CardDescription>What the study runs against. Leave both on the built-in simulated demo, or pick your tenant&apos;s registered application and imported dataset. Anything not chosen is omitted from the request and stays the demo.</CardDescription>
    </CardHeader>
  );

  if (demo) {
    return (
      <Card>
        {header}
        <CardContent>
          <Callout tone="info" title="Demo mode pins the built-in targets">
            The demo request always runs on the built-in simulated application, its demo dataset and its search space. Turn demo mode off to choose registered targets.
          </Callout>
        </CardContent>
      </Card>
    );
  }

  const missing = isMissingEndpoint(apps.error) && isMissingEndpoint(datasets.error);
  if (missing) {
    return (
      <Card>
        {header}
        <CardContent>
          <NotSupported
            id="b-targets"
            label="Registered targets"
            reason="This backend has no /api/applications or /api/datasets endpoint (it predates the catalog API), so studies can only run on the built-in simulated application and dataset."
          />
        </CardContent>
      </Card>
    );
  }

  const registeredApps = (apps.data?.items ?? []).filter((a) => !a.builtin && a.id !== DEMO_APPLICATION_ID);
  const importedDatasets = (datasets.data?.items ?? []).filter((d) => !d.builtin && d.id !== "demo");
  const currentDataset = importedDatasets.find((d) => d.id === t.datasetId);

  function onApplication(id: string) {
    const r = withApplication(form, id);
    setNotice(
      r.dropped
        ? "The saved search space you had chosen is linked to another application, so it was cleared" + (r.switched ? " and the search space switched to a custom selection." : ".")
        : r.switched
          ? "The search space switched to “Custom selection”: the built-in demo space names parameters a registered application may not support. Pick the parameters to tune, or choose a saved search space."
          : null,
    );
    setForm(r.form);
  }

  function onDataset(id: string) {
    setNotice(null);
    if (!id) return setForm({ ...form, target: { ...t, datasetId: "", datasetVersion: "" } });
    const d = importedDatasets.find((x) => x.id === id);
    // pin the current version explicitly: what the request shows is exactly what runs
    setForm({ ...form, target: { ...t, datasetId: id, datasetVersion: d ? String(d.current_version) : "" } });
  }

  return (
    <Card>
      {header}
      <CardContent className="flex flex-col gap-5">
        {apps.isPending || datasets.isPending ? <LoadingState label="Loading registered applications and datasets" rows={2} /> : null}
        {apps.isError && !isMissingEndpoint(apps.error) ? <ErrorState error={apps.error} onRetry={() => void apps.refetch()} /> : null}
        {datasets.isError && !isMissingEndpoint(datasets.error) ? <ErrorState error={datasets.error} onRetry={() => void datasets.refetch()} /> : null}
        {notice ? <Callout tone="warning" title="Search space changed">{notice}</Callout> : null}

        <div className="grid gap-4 md:grid-cols-2">
          <Field
            id="b-app"
            label="Application"
            hint={t.applicationId ? "Its real capabilities are checked before the first trial; unsupported parameters are refused." : "Built-in simulated legal-RAG application (default). Register your own on the Applications screen."}
            error={errors.application_id}
          >
            {(a) => (
              <Select {...a} value={t.applicationId} disabled={apps.isPending || !!(apps.isError && isMissingEndpoint(apps.error))} onChange={(e) => onApplication(e.target.value)}>
                <option value="">Built-in simulated demo application (default)</option>
                {registeredApps.map((app) => (
                  <option key={app.id} value={app.id}>
                    {app.name} · {app.type}
                  </option>
                ))}
              </Select>
            )}
          </Field>

          <Field
            id="b-dataset"
            label="Dataset"
            hint={t.datasetId ? "Needs cases in train, validation and holdout. The holdout is evaluated exactly once." : "Built-in synthetic legal dataset (default). Import your own on the Dataset Studio."}
            error={errors.dataset_id}
          >
            {(a) => (
              <Select {...a} value={t.datasetId} disabled={datasets.isPending || !!(datasets.isError && isMissingEndpoint(datasets.error))} onChange={(e) => onDataset(e.target.value)}>
                <option value="">Built-in demo dataset (default)</option>
                {importedDatasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} · {d.n_versions} version{d.n_versions === 1 ? "" : "s"}
                  </option>
                ))}
              </Select>
            )}
          </Field>

          {t.applicationId ? <ApplicationDetails applicationId={t.applicationId} /> : <div className="hidden md:block" />}

          {t.datasetId ? (
            <div className="flex flex-col gap-3">
              <Field id="b-dataset-version" label="Dataset version" hint="Pinned: this exact immutable version is used." error={errors.dataset_version}>
                {(a) => (
                  <Select {...a} value={t.datasetVersion} disabled={versions.isPending} onChange={(e) => setForm({ ...form, target: { ...t, datasetVersion: e.target.value } })}>
                    <option value="">Current version (resolved and pinned by the backend)</option>
                    {(versions.data?.items ?? []).map((v) => (
                      <option key={v.version} value={String(v.version)}>
                        v{v.version}
                        {v.version === currentDataset?.current_version ? " (current)" : ""} · {hashOf(v.content_hash)}
                        {v.note ? ` · ${v.note}` : ""}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              {versions.isError ? <ErrorState error={versions.error} onRetry={() => void versions.refetch()} /> : null}
              <DatasetDetails target={t} />
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">The demo dataset is a single fixed version.</p>
          )}
        </div>

        {t.applicationId && !t.datasetId ? (
          <Callout tone="info" title="Registered application, demo dataset">
            The built-in demo dataset holds legal-domain questions. For your own application, import a dataset of its domain and choose it here.
          </Callout>
        ) : null}
        {t.datasetId || form.searchSpace === "saved" ? (
          <Callout tone="info" title="Versions are pinned">
            {PINNING_EXPLANATION}
          </Callout>
        ) : null}
      </CardContent>
    </Card>
  );
}

/** In the search-space card when "Saved search space" is chosen: id + version, filtered to what the application accepts. */
export function SavedSpacePicker({ form, setForm, errors }: { form: BuilderForm; setForm: (f: BuilderForm) => void; errors: FormErrors }) {
  const list = useSearchSpaces();
  const t = form.target;
  const versions = useSearchSpaceVersions(t.searchSpaceId || null);

  if (list.isPending) return <LoadingState label="Loading saved search spaces" rows={1} />;
  if (list.isError) {
    return isMissingEndpoint(list.error) ? (
      <NotSupported id="b-saved-space" label="Saved search spaces" reason="This backend has no /api/search-spaces endpoint (it predates the catalog API), so a study cannot run on a saved search space." />
    ) : (
      <ErrorState error={list.error} onRetry={() => void list.refetch()} />
    );
  }

  const appKey = t.applicationId || DEMO_APPLICATION_ID;
  const all = list.data.items;
  // linked to another application = not usable with this one (the backend answers 422); unlinked ones fit any
  const usable = all.filter((s) => s.application_id === null || s.application_id === appKey);
  const hidden = all.length - usable.length;
  const chosen = all.find((s) => s.id === t.searchSpaceId);

  function onSpace(id: string) {
    const s = usable.find((x) => x.id === id);
    setForm({ ...form, target: { ...t, searchSpaceId: id, searchSpaceVersion: s ? String(s.current_version) : "", searchSpaceApplicationId: s ? s.application_id : null } });
  }

  return (
    <div className="flex flex-col gap-3" data-testid="saved-space-picker">
      <Field
        id="b-saved-space"
        label="Saved search space"
        hint={`${usable.length} usable with ${t.applicationId ? "the selected application" : "the built-in demo application"}${hidden > 0 ? `; ${hidden} hidden because ${hidden === 1 ? "it is" : "they are"} linked to another application` : ""}.`}
        error={errors.search_space_id}
      >
        {(a) => (
          <Select {...a} value={t.searchSpaceId} onChange={(e) => onSpace(e.target.value)}>
            <option value="">Choose…</option>
            {usable.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} · {s.current_version} version{s.current_version === 1 ? "" : "s"}
                {s.application_id ? " · linked" : ""}
              </option>
            ))}
          </Select>
        )}
      </Field>
      {chosen ? (
        <>
          <Field id="b-saved-space-version" label="Search-space version" hint="Pinned: this exact immutable version is used." error={errors.search_space_version}>
            {(a) => (
              <Select {...a} value={t.searchSpaceVersion} disabled={versions.isPending} onChange={(e) => setForm({ ...form, target: { ...t, searchSpaceVersion: e.target.value } })}>
                <option value="">Current version (resolved and pinned by the backend)</option>
                {(versions.data?.items ?? []).map((v) => (
                  <option key={v.version} value={String(v.version)}>
                    v{v.version}
                    {v.version === chosen.current_version ? " (current)" : ""} · {hashOf(v.content_hash)}
                    {v.note ? ` · ${v.note}` : ""}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          {versions.isError ? <ErrorState error={versions.error} onRetry={() => void versions.refetch()} /> : null}
          <p className="text-sm text-muted-foreground">
            {chosen.description || "No description."} {chosen.application_id ? "Linked to an application: it can only be used with that application." : "Not linked to an application: it can be used with any."}
          </p>
        </>
      ) : null}
      <p className="text-xs text-muted-foreground">Parameters the application does not support are refused by the backend before the first trial; nothing is silently ignored.</p>
    </div>
  );
}
