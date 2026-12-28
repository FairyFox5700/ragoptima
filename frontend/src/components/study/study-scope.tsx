"use client";

import { useQueryClient } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Field, Input, Select } from "@/components/ui/form";
import { Card, CardContent } from "@/components/ui/card";
import { EmptyState, ErrorState, InlineLink, LoadingState, PageHeader } from "@/components/state";
import { useApi } from "@/lib/api/context";
import { useStudy } from "@/lib/api/hooks";
import { useStudies } from "@/lib/api/hooks-platform";
import { isApiError } from "@/lib/api/errors";
import type { Study } from "@/lib/api/schemas";
import { shortId } from "@/lib/format";
import { forgetStudy, rememberStudy, studiesStore } from "@/lib/stores";

/** Current study id: `?study=` wins, otherwise the most recently remembered study. */
export function useStudySelection() {
  const sp = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const remembered = studiesStore.use();
  const server = useStudies({ limit: 50, offset: 0 });
  // null: this backend has no studies list, GET /api/optimization (or the call failed) → fall back to remembered ids
  const listed = useMemo(() => (server.data ? [...server.data.items].sort((a, b) => b.created_at.localeCompare(a.created_at)) : null), [server.data]);
  const param = sp.get("study");
  const id = param ?? remembered[0]?.id ?? listed?.[0]?.id ?? null;
  const select = (next: string) => router.replace(`${pathname}?study=${encodeURIComponent(next)}`);
  return { id, remembered, listed, total: server.data?.total ?? null, select };
}

export function StudyPicker({ id, remembered, listed, total, select }: ReturnType<typeof useStudySelection>) {
  const api = useApi();
  const qc = useQueryClient();
  const options = (listed ?? remembered).map((r) => ({ id: r.id, name: r.name }));
  const [manual, setManual] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function open(e: FormEvent) {
    e.preventDefault();
    const target = manual.trim();
    if (!target) return;
    setBusy(true);
    setErr(null);
    try {
      const s = await api.study(target);
      qc.setQueryData(["study", s.id], s);
      rememberStudy({ id: s.id, name: s.name, algorithm: s.algorithm });
      setManual("");
      select(s.id);
    } catch (e2) {
      setErr(isApiError(e2) ? e2.message : String(e2));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="mb-5">
      <CardContent className="grid gap-4 md:grid-cols-2">
        <Field id="study-select" label="Study" hint={listed ? `Studies of your tenant on this backend (${total ?? listed.length}).` : "Studies started or opened in this browser (this backend has no studies list)."}>
          {(aria) => (
            <div className="flex gap-2">
              <Select {...aria} value={id ?? ""} onChange={(e) => select(e.target.value)} disabled={options.length === 0 && !id}>
                {options.length === 0 && !id ? <option value="">No studies yet</option> : null}
                {id && !options.some((r) => r.id === id) ? <option value={id}>{shortId(id)} (from link)</option> : null}
                {options.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} · {shortId(r.id)}
                  </option>
                ))}
              </Select>
              {!listed && id && remembered.some((r) => r.id === id) ? (
                <Button variant="outline" aria-label="Forget this study in this browser" onClick={() => forgetStudy(id)}>
                  Forget
                </Button>
              ) : null}
            </div>
          )}
        </Field>
        <form onSubmit={open}>
          <Field id="study-open" label="Open a study by id" error={err}>
            {(aria) => (
              <div className="flex gap-2">
                <Input {...aria} value={manual} onChange={(e) => setManual(e.target.value)} placeholder="e.g. a8b7f47a-92e5-…" autoComplete="off" spellCheck={false} />
                <Button type="submit" variant="secondary" disabled={busy || manual.trim() === ""}>
                  {busy ? "Opening…" : "Open"}
                </Button>
              </div>
            )}
          </Field>
        </form>
      </CardContent>
    </Card>
  );
}

/** Study-scoped screen frame: header, study picker, then the study (loading / error / empty handled). */
export function StudyScope({
  title,
  description,
  children,
  pollWhileRunning,
  emptyHint,
}: {
  title: string;
  description: string;
  children: (study: Study) => ReactNode;
  pollWhileRunning?: boolean;
  emptyHint?: ReactNode;
}) {
  const sel = useStudySelection();
  const study = useStudy(sel.id, { pollWhileRunning });

  let body: ReactNode;
  if (!sel.id) {
    body = (
      <EmptyState
        title="No study selected"
        description={
          emptyHint ?? (
            <>
              Start one in the <InlineLink href="/experiments/new">Experiment Builder</InlineLink>, or open an existing study by id above.
            </>
          )
        }
      />
    );
  } else if (study.isPending) {
    body = <LoadingState label="Loading study" />;
  } else if (study.isError) {
    body = (
      <ErrorState
        error={study.error}
        onRetry={() => void study.refetch()}
        title={isApiError(study.error) && study.error.isNotFound ? "This study does not exist on the connected backend" : undefined}
      />
    );
  } else {
    body = children(study.data);
  }

  return (
    <>
      <PageHeader title={title} description={description} />
      <StudyPicker {...sel} />
      {body}
    </>
  );
}
