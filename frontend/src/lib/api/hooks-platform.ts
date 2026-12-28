"use client";

/** Hooks for background jobs, the studies list and the analytics API. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useApi } from "./context";
import { isApiError, isMissingEndpoint } from "./errors";
import type { JobRequest } from "./schemas";
import type { AnalysisQuery, CompareRequest } from "./schemas-analytics";
import { isTerminal, type Job } from "./schemas-platform";


// ----------------------------------------------------------------------------- studies list
/** `GET /api/studies`; check `isMissingEndpoint(q.error)` to fall back to browser-remembered ids. */
export function useStudies(q: { limit: number; offset: number }) {
  const api = useApi();
  return useQuery({
    queryKey: ["studies", q],
    queryFn: ({ signal }) => api.studies(q, { signal }),
    placeholderData: (prev) => prev,
    staleTime: 15_000,
  });
}

// ----------------------------------------------------------------------------- jobs
export function useJob(id: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: ["job", id],
    enabled: !!id,
    queryFn: ({ signal }) => api.job(id!, { signal }),
    refetchInterval: (q) => (q.state.data && isTerminal(q.state.data) ? false : 1500),
  });
}
export function useJobs(q: { limit: number; offset: number; status?: string }) {
  const api = useApi();
  return useQuery({
    queryKey: ["jobs", q],
    queryFn: ({ signal }) => api.jobs(q, { signal }),
    placeholderData: (prev) => prev,
    refetchInterval: (query) => (query.state.data?.items.some((j) => !isTerminal(j)) ? 3000 : false),
  });
}
export function useSubmitJob() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { body: JobRequest; idempotencyKey: string }) => api.submitJob(v.body, v.idempotencyKey),
    onSuccess: (job) => {
      qc.setQueryData(["job", job.id], job);
      void qc.invalidateQueries({ queryKey: ["jobs"] });
    },
  });
}
export type JobAction = "pause" | "resume" | "cancel";
export function useJobControl() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; action: JobAction }): Promise<Job> =>
      v.action === "pause" ? api.pauseJob(v.id) : v.action === "resume" ? api.resumeJob(v.id) : api.cancelJob(v.id),
    onSuccess: (job) => {
      qc.setQueryData(["job", job.id], job);
      void qc.invalidateQueries({ queryKey: ["jobs"] });
      if (job.study_id) void qc.invalidateQueries({ queryKey: ["study", job.study_id] });
    },
  });
}

// ----------------------------------------------------------------------------- analytics
/** Analyses are read-only GETs that the backend computes once and then serves from storage. */
export function useImportance(id: string | null, q: AnalysisQuery) {
  const api = useApi();
  return useQuery({
    queryKey: ["analysis", "importance", id, q],
    enabled: !!id,
    queryFn: ({ signal }) => api.parameterImportance(id!, q, { signal }),
    staleTime: 5 * 60_000,
  });
}
export function useSensitivity(id: string | null, q: AnalysisQuery) {
  const api = useApi();
  return useQuery({
    queryKey: ["analysis", "sensitivity", id, q],
    enabled: !!id,
    queryFn: ({ signal }) => api.sensitivity(id!, q, { signal }),
    staleTime: 5 * 60_000,
  });
}
export function useRecommendations(id: string | null, q: AnalysisQuery = {}) {
  const api = useApi();
  return useQuery({
    queryKey: ["analysis", "recommendations", id, q],
    enabled: !!id,
    queryFn: ({ signal }) => api.recommendations(id!, q, { signal }),
    staleTime: 5 * 60_000,
  });
}
/** Forces a recompute (`refresh=true`) and replaces the cached analysis. */
export function useRecompute(kind: "importance" | "sensitivity" | "recommendations", id: string, q: AnalysisQuery) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (): Promise<unknown> => {
      const fresh = { ...q, refresh: true };
      return kind === "importance" ? api.parameterImportance(id, fresh) : kind === "sensitivity" ? api.sensitivity(id, fresh) : api.recommendations(id, fresh);
    },
    onSuccess: (data) => qc.setQueryData(["analysis", kind, id, q], data),
  });
}

export function useCreateComparison() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CompareRequest) => api.createComparison(body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["comparisons"] }),
  });
}
export function useComparisons(studyId: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: ["comparisons", studyId],
    enabled: !!studyId,
    queryFn: ({ signal }) => api.comparisons({ study_id: studyId!, limit: 20 }, { signal }),
  });
}
export function useComparisonById(id: string | null) {
  const api = useApi();
  return useQuery({ queryKey: ["comparison-by-id", id], enabled: !!id, queryFn: ({ signal }) => api.comparisonById(id!, { signal }) });
}

/** 404 = no analytics report has been generated for this study yet → `null` (a normal empty state). */
export function useReportAnalytics(id: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: ["report-analytics", id],
    enabled: !!id,
    queryFn: async ({ signal }) => {
      try {
        return await api.reportAnalytics(id!, { signal });
      } catch (e) {
        if (isApiError(e) && e.isNotFound && !isMissingEndpoint(e)) return null;
        throw e;
      }
    },
  });
}
export function useGenerateReportAnalytics(id: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.generateReportAnalytics(id),
    onSuccess: (data) => qc.setQueryData(["report-analytics", id], data),
  });
}
