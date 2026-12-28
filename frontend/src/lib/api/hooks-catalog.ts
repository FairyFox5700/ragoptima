"use client";

/**
 * TanStack Query hooks for the catalog API: applications/connectors, parameters, configurations,
 * search spaces and datasets. Mutations invalidate exactly the lists they change.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useApi } from "./context";
import type { ConfigValues } from "./schemas";
import type {
  ApplicationCreate,
  ConfigurationCreate,
  CustomParameterCreate,
  DatasetCreate,
  DatasetImport,
  SearchSpaceCreate,
} from "./schemas-catalog";

const STATIC = { staleTime: 60_000 } as const;


// ----------------------------------------------------------------------------- applications
export function useConnectorTypes() {
  const api = useApi();
  return useQuery({ queryKey: ["connector-types"], queryFn: ({ signal }) => api.connectorTypes({ signal }), ...STATIC });
}
export function useApplications() {
  const api = useApi();
  return useQuery({ queryKey: ["applications"], queryFn: ({ signal }) => api.applications({}, { signal }), });
}
export function useApplicationCapabilities(id: string | null, live: boolean) {
  const api = useApi();
  return useQuery({
    queryKey: ["application-capabilities", id, live],
    enabled: !!id,
    queryFn: ({ signal }) => api.applicationCapabilities(id!, live, { signal }),
   
    ...STATIC,
  });
}
export function useValidateConnector() {
  const api = useApi();
  return useMutation({ mutationFn: (body: { type: string; spec: Record<string, unknown> }) => api.validateConnector(body) });
}
export function useRegisterApplication() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ApplicationCreate) => api.createApplication(body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["applications"] }),
  });
}
export function useDeleteApplication() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.deleteApplication(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["applications"] }),
  });
}
export function useTestConnection() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; query: string | null }) => api.testConnection(v.id, v.query),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["applications"] }),
  });
}
export function usePreviewRequest() {
  const api = useApi();
  return useMutation({ mutationFn: (v: { id: string; query: string; config?: ConfigValues }) => api.previewRequest(v.id, { query: v.query, config: v.config }) });
}

// ----------------------------------------------------------------------------- parameters / constraints
export function useParameterList(filter: { source?: "builtin" | "custom"; application_id?: string | null; category?: string } = {}) {
  const api = useApi();
  return useQuery({ queryKey: ["parameters", "list", filter], queryFn: ({ signal }) => api.parameterList(filter, { signal }), ...STATIC });
}
export function useConstraints() {
  const api = useApi();
  return useQuery({ queryKey: ["constraints"], queryFn: ({ signal }) => api.constraints({ signal }), ...STATIC });
}
export function useCreateParameter() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CustomParameterCreate) => api.createParameter(body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["parameters"] }),
  });
}
export function useDeleteParameter() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.deleteParameter(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["parameters"] }),
  });
}

// ----------------------------------------------------------------------------- configurations
export function useConfigurations() {
  const api = useApi();
  return useQuery({ queryKey: ["configurations"], queryFn: ({ signal }) => api.configurations({}, { signal }), });
}
export function useSaveConfiguration() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ConfigurationCreate) => api.createConfiguration(body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["configurations"] }),
  });
}
export function useDeriveConfiguration() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; overrides: ConfigValues; name?: string }) => api.deriveConfiguration(v.id, { overrides: v.overrides, name: v.name }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["configurations"] }),
  });
}
export function useConfigurationHistory(id: string | null) {
  const api = useApi();
  return useQuery({ queryKey: ["configuration-history", id], enabled: !!id, queryFn: ({ signal }) => api.configurationHistory(id!, { signal }) });
}
export function useConfigurationDiff(a: string | null, b: string | null) {
  const api = useApi();
  return useQuery({ queryKey: ["configuration-diff", a, b], enabled: !!a && !!b && a !== b, queryFn: ({ signal }) => api.configurationDiff(a!, b!, { signal }) });
}

// ----------------------------------------------------------------------------- search spaces
export function useSearchSpaces() {
  const api = useApi();
  return useQuery({ queryKey: ["search-spaces"], queryFn: ({ signal }) => api.searchSpaces({}, { signal }), });
}
export function useSearchSpaceVersions(id: string | null) {
  const api = useApi();
  return useQuery({ queryKey: ["search-space-versions", id], enabled: !!id, queryFn: ({ signal }) => api.searchSpaceVersions(id!, { signal }), staleTime: 30_000 });
}
export function useValidateSearchSpace() {
  const api = useApi();
  return useMutation({ mutationFn: (body: { definition: SearchSpaceCreate["definition"]; application_id?: string | null }) => api.validateSearchSpace(body) });
}
export function useSaveSearchSpace() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SearchSpaceCreate) => api.createSearchSpace(body),
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: ["search-spaces"] }), qc.invalidateQueries({ queryKey: ["search-space-versions"] })]),
  });
}
export function useDeleteSearchSpace() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.deleteSearchSpace(id),
    onSuccess: (_r, id) => {
      qc.removeQueries({ queryKey: ["search-space-versions", id] });
      return qc.invalidateQueries({ queryKey: ["search-spaces"] });
    },
  });
}

// ----------------------------------------------------------------------------- datasets
export function useDatasets() {
  const api = useApi();
  return useQuery({ queryKey: ["datasets"], queryFn: ({ signal }) => api.datasets({}, { signal }), });
}
export function useDatasetStatistics(id: string | null, version?: number | null) {
  const api = useApi();
  return useQuery({
    queryKey: ["dataset-stats", id, version ?? "current"],
    enabled: !!id,
    queryFn: ({ signal }) => api.datasetStats(id!, { signal }, version ?? undefined),
    staleTime: 30_000,
  });
}
export function useDatasetQuality(id: string | null) {
  const api = useApi();
  return useQuery({ queryKey: ["dataset-quality", id], enabled: !!id, queryFn: ({ signal }) => api.datasetQuality(id!, { signal }), staleTime: 30_000 });
}
export function useDatasetVersions(id: string | null) {
  const api = useApi();
  return useQuery({ queryKey: ["dataset-versions", id], enabled: !!id, queryFn: ({ signal }) => api.datasetVersions(id!, { signal }), staleTime: 30_000 });
}
export function useDatasetCases(id: string | null, q: { limit: number; offset: number; partition?: "train" | "validation"; q?: string }) {
  const api = useApi();
  return useQuery({
    queryKey: ["dataset-cases", id, q],
    enabled: !!id,
    queryFn: ({ signal }) => api.datasetCases(id!, q, { signal }),
    placeholderData: (prev) => prev,
  });
}
export function useImportDataset() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: DatasetImport) => api.importDataset(body),
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: ["datasets"] }), qc.invalidateQueries({ queryKey: ["dataset-versions"] }), qc.invalidateQueries({ queryKey: ["dataset-stats"] })]),
  });
}
export function useCreateDataset() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: DatasetCreate) => api.createDataset(body),
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: ["datasets"] }), qc.invalidateQueries({ queryKey: ["dataset-versions"] }), qc.invalidateQueries({ queryKey: ["dataset-stats"] })]),
  });
}
export function useDeleteDataset() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.deleteDataset(id),
    onSuccess: (_r, id) => {
      // the deleted dataset's own queries are dropped, not refetched (a refetch would 404)
      qc.removeQueries({ queryKey: ["dataset-versions", id] });
      qc.removeQueries({ queryKey: ["dataset-stats", id] });
      return qc.invalidateQueries({ queryKey: ["datasets"] });
    },
  });
}
