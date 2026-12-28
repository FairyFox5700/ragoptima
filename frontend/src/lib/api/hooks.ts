"use client";

import { useMutation, useQuery, useQueryClient, type UseQueryOptions } from "@tanstack/react-query";
import { useApi } from "./context";
import { fetchAllTrials, type TrialQuery } from "./client";
import { isApiError } from "./errors";
import type { ConfigValues, ExportRequest } from "./schemas";

const STATIC = { staleTime: 60_000 } as const;

export function useHealth() {
  const api = useApi();
  return useQuery({ queryKey: ["health"], queryFn: ({ signal }) => api.health({ signal }), staleTime: 10_000 });
}
export function useCapabilities() {
  const api = useApi();
  return useQuery({ queryKey: ["capabilities"], queryFn: ({ signal }) => api.capabilities({ signal }), ...STATIC });
}
export function useParameters() {
  const api = useApi();
  return useQuery({ queryKey: ["parameters"], queryFn: ({ signal }) => api.parameters({ signal }), ...STATIC });
}
export function useDatasetStats() {
  const api = useApi();
  return useQuery({ queryKey: ["dataset-stats"], queryFn: ({ signal }) => api.datasetStatistics({ signal }), ...STATIC });
}
export function useEvaluations(q: { kind?: string; study_id?: string; limit?: number; offset?: number } = {}) {
  const api = useApi();
  return useQuery({ queryKey: ["evaluations", q], queryFn: ({ signal }) => api.evaluations(q, { signal }) });
}

type Opt<T> = Partial<Pick<UseQueryOptions<T>, "enabled" | "refetchInterval">>;

export function useStudy(id: string | null, opts: { pollWhileRunning?: boolean } = {}) {
  const api = useApi();
  return useQuery({
    queryKey: ["study", id],
    enabled: !!id,
    queryFn: ({ signal }) => api.study(id!, { signal }),
    refetchInterval: opts.pollWhileRunning ? (q) => (q.state.data?.status === "running" || q.state.data?.status === "created" ? 1500 : false) : false,
    retry: (n, err) => !(isApiError(err) && err.kind === "http") && n < 2,
  });
}

export function useTrials(id: string | null, q: TrialQuery, opts: { poll?: boolean } = {}) {
  const api = useApi();
  return useQuery({
    queryKey: ["trials", id, q],
    enabled: !!id,
    queryFn: ({ signal }) => api.trials(id!, q, { signal }),
    refetchInterval: opts.poll ? 1500 : false,
    placeholderData: (prev) => prev,
  });
}

export function useAllTrials(id: string | null, opts: { poll?: boolean } = {}) {
  const api = useApi();
  return useQuery({
    queryKey: ["trials-all", id],
    enabled: !!id,
    queryFn: ({ signal }) => fetchAllTrials(api, id!, { signal }),
    refetchInterval: opts.poll ? 1500 : false,
  });
}

export function useBestTrials(id: string | null, n = 5) {
  const api = useApi();
  return useQuery({ queryKey: ["best-trials", id, n], enabled: !!id, queryFn: ({ signal }) => api.bestTrials(id!, n, { signal }) });
}
export function usePareto(id: string | null) {
  const api = useApi();
  return useQuery({ queryKey: ["pareto", id], enabled: !!id, queryFn: ({ signal }) => api.pareto(id!, { signal }) });
}
/** 404 (no holdout comparison yet) is a legitimate empty state, so it resolves to `null`. */
export function useComparison(id: string | null, opts: Opt<unknown> = {}) {
  const api = useApi();
  return useQuery({
    queryKey: ["comparison", id],
    enabled: !!id && opts.enabled !== false,
    queryFn: async ({ signal }) => {
      try {
        return await api.comparison(id!, { signal });
      } catch (e) {
        if (isApiError(e) && e.isNotFound && e.code === "not_found" && /no holdout comparison/i.test(e.message)) return null;
        throw e;
      }
    },
  });
}
export function useReport(id: string | null) {
  const api = useApi();
  return useQuery({ queryKey: ["report", id], enabled: !!id, queryFn: ({ signal }) => api.report(id!, { signal }) });
}

export function useValidateConfig() {
  const api = useApi();
  return useMutation({ mutationFn: (v: { values: ConfigValues; applicationId?: string | null }) => api.validateConfig(v.values, { application_id: v.applicationId }) });
}
export function useRunBaseline() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.runBaseline(),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["evaluations"] }),
  });
}
export function useExportConfig(studyId: string | null) {
  const api = useApi();
  return useMutation({ mutationFn: (body: ExportRequest) => api.exportConfig(studyId!, body) });
}
