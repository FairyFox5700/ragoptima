/**
 * Zod contracts for the catalog API (connectors/applications, configurations, search spaces, datasets).
 * Derived from `src/ragoptima/api/routers/*` and docs/CONNECTORS.md, docs/DATASETS.md; the fixtures in
 * e2e/fixtures (`application-*.json`, `configuration-*.json`, `search-space-*.json`, `dataset-*.json`) were
 * recorded from the merged backend and are asserted against these schemas in schemas.test.ts.
 */
import { z } from "zod";
import "@/lib/zod-config";
import { CapabilitySet, ConfigDiff, ConfigValues, ParamRange, ParamValue, QualityIssue, SearchSpace } from "./schemas";

/** `{total, limit, offset, items}` list envelope used by every catalog list endpoint. */
export function pageOf<T extends z.ZodType>(item: T) {
  return z.object({ total: z.number(), limit: z.number().optional(), offset: z.number().optional(), items: z.array(item) });
}

// ----------------------------------------------------------------------------- applications / connectors
export const ApplicationRecord = z.object({
  id: z.string(),
  name: z.string(),
  type: z.string(),
  description: z.string(),
  spec: z.record(z.string(), z.unknown()),
  spec_hash: z.string(),
  version: z.number(),
  builtin: z.boolean(),
  last_test: z.unknown().nullish(),
  last_test_at: z.string().nullish(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type ApplicationRecord = z.infer<typeof ApplicationRecord>;
export const ApplicationPage = pageOf(ApplicationRecord);
export type ApplicationPage = z.infer<typeof ApplicationPage>;

export const ApplicationCreate = z.object({
  name: z.string().trim().min(1, "Name is required").max(200),
  type: z.string().min(1),
  description: z.string().max(2000),
  spec: z.record(z.string(), z.unknown()),
});
export type ApplicationCreate = z.infer<typeof ApplicationCreate>;

export const ConnectorType = z.object({
  key: z.string(),
  display_name: z.string(),
  description: z.string(),
  native: z.boolean(),
  configurable_via_api: z.boolean(),
  extra: z.string().nullable(),
  available: z.boolean(),
  unavailable_reason: z.string().nullable(),
  registered_factories: z.array(z.string()),
});
export type ConnectorType = z.infer<typeof ConnectorType>;
export const ConnectorTypes = z.object({
  items: z.array(ConnectorType),
  egress_policy: z.object({ allow_private_networks: z.boolean(), allow_insecure_http: z.boolean(), allow_list_active: z.boolean() }),
  note: z.string(),
});
export type ConnectorTypes = z.infer<typeof ConnectorTypes>;

export const SpecValidation = z.object({
  valid: z.boolean(),
  type: z.string(),
  normalized: z.record(z.string(), z.unknown()),
  warnings: z.array(z.string()),
  capabilities: CapabilitySet,
});
export type SpecValidation = z.infer<typeof SpecValidation>;

export const ApplicationCapabilities = z.object({
  application_id: z.string(),
  live: z.boolean(),
  capabilities: CapabilitySet,
  registry_parameters: z.array(z.string()).optional(),
});
export type ApplicationCapabilities = z.infer<typeof ApplicationCapabilities>;

export const ConnectionStep = z.object({
  step: z.string(),
  ok: z.boolean(),
  detail: z.string(),
  error_code: z.string().nullish(),
  duration_ms: z.number(),
});
export const ConnectionTest = z.object({
  application_id: z.string(),
  ok: z.boolean(),
  steps: z.array(ConnectionStep),
  duration_ms: z.number(),
  sample: z
    .object({
      answer_preview: z.string(),
      n_documents: z.number(),
      n_citations: z.number(),
      abstained: z.boolean(),
      latency_ms: z.number().nullable(),
      latency_source: z.string(),
      token_usage_reported: z.boolean(),
      warnings: z.array(z.string()),
      simulated: z.boolean(),
    })
    .nullish(),
  capabilities: CapabilitySet.nullish(),
});
export type ConnectionTest = z.infer<typeof ConnectionTest>;

export const RequestPreview = z.object({
  sent: z.boolean(),
  method: z.string(),
  url: z.string(),
  query: z.record(z.string(), z.unknown()),
  headers: z.record(z.string(), z.string()),
  body: z.unknown().nullable(),
  configuration: z.record(z.string(), ParamValue),
});
export type RequestPreview = z.infer<typeof RequestPreview>;

// ----------------------------------------------------------------------------- parameters / configurations
export const ConstraintRecord = z.object({
  id: z.string(),
  message: z.string(),
  requires: z.array(z.string()),
  source: z.string(),
});
export const ConstraintList = z.object({ total: z.number(), items: z.array(ConstraintRecord) });
export type ConstraintList = z.infer<typeof ConstraintList>;

/** Body of POST /api/configurations/parameters (ParameterDefinition: id, display_name, category, type, default, …). */
export const CustomParameterCreate = z.object({
  id: z.string().trim().regex(/^[a-z][a-z0-9_]{1,63}$/, "Use lowercase letters, digits and underscores (2–64 chars, starting with a letter)."),
  display_name: z.string().trim().min(1, "Display name is required"),
  category: z.string().trim().min(1, "Category is required"),
  type: z.enum(["int", "float", "bool", "categorical"]),
  default: ParamValue,
  minimum: z.number().nullable(),
  maximum: z.number().nullable(),
  step: z.number().nullable(),
  choices: z.array(ParamValue).nullable(),
  tunable: z.boolean(),
  requires_reindex: z.boolean(),
  description: z.string(),
});
export type CustomParameterCreate = z.infer<typeof CustomParameterCreate>;

export const ConfigurationRecord = z.object({
  config_id: z.string(),
  version: z.number(),
  hash: z.string(),
  parent_id: z.string().nullable(),
  description: z.string(),
  values: ConfigValues,
  created_at: z.string(),
  name: z.string().nullable(),
  application_id: z.string().nullable(),
  tags: z.array(z.string()),
  warnings: z.array(z.string()).optional(),
  requires_reindex_vs_parent: z.boolean().optional(),
});
export type ConfigurationRecord = z.infer<typeof ConfigurationRecord>;
export const ConfigurationPage = pageOf(ConfigurationRecord);
export const ConfigurationHistory = z.object({ total: z.number(), items: z.array(ConfigurationRecord) });
export const ConfigurationDiff = z.object({
  from: z.string(),
  to: z.string(),
  changes: ConfigDiff,
  requires_reindex: z.boolean(),
  same_hash: z.boolean(),
});
export type ConfigurationDiff = z.infer<typeof ConfigurationDiff>;

export const ConfigurationCreate = z.object({
  values: ConfigValues,
  name: z.string().trim().min(1, "Name is required").max(200),
  description: z.string().max(2000),
  application_id: z.string().nullable(),
  tags: z.array(z.string()).max(50),
});
export type ConfigurationCreate = z.infer<typeof ConfigurationCreate>;

// ----------------------------------------------------------------------------- search spaces
export const SearchSpaceAnalysis = z.object({
  valid: z.boolean(),
  errors: z.array(z.string()),
  warnings: z.array(z.string()),
  dimensions: z.number(),
  reindex_parameters: z.array(z.string()),
  estimated_grid_size: z.number().nullable(),
  grid_note: z.string().nullable(),
  parameters: z.array(
    z.object({
      id: z.string(),
      type: z.string(),
      low: z.number().nullable(),
      high: z.number().nullable(),
      step: z.number().nullable(),
      choices: z.array(ParamValue).nullable(),
      requires_reindex: z.boolean(),
      depends_on: z.record(z.string(), z.array(ParamValue)),
    }),
  ),
});
export type SearchSpaceAnalysis = z.infer<typeof SearchSpaceAnalysis>;

export const SearchSpaceRecord = z.object({
  id: z.string(),
  name: z.string(),
  description: z.string(),
  application_id: z.string().nullable(),
  current_version: z.number(),
  version: z.number(),
  definition: SearchSpace,
  content_hash: z.string(),
  note: z.string(),
  version_created_at: z.string(),
  created_at: z.string(),
  updated_at: z.string(),
  analysis: SearchSpaceAnalysis.optional(),
});
export type SearchSpaceRecord = z.infer<typeof SearchSpaceRecord>;
export const SearchSpacePage = pageOf(SearchSpaceRecord);
export const SearchSpaceVersions = z.object({
  total: z.number(),
  items: z.array(z.object({ version: z.number(), content_hash: z.string(), note: z.string(), created_at: z.string() })),
});
export const SearchSpaceCreate = z.object({
  name: z.string().trim().min(1, "Name is required").max(200),
  description: z.string().max(2000),
  application_id: z.string().nullable(),
  definition: z.object({
    parameters: z.record(z.string(), ParamRange.nullable()),
    grid_points: z.number().int().min(2).optional(),
    max_grid_size: z.number().int().min(1).optional(),
  }),
  note: z.string().max(1000),
});
export type SearchSpaceCreate = z.infer<typeof SearchSpaceCreate>;

// ----------------------------------------------------------------------------- datasets
export const DatasetRecord = z.object({
  id: z.string(),
  name: z.string(),
  description: z.string(),
  tags: z.array(z.string()),
  current_version: z.number(),
  n_versions: z.number(),
  builtin: z.boolean(),
  content_hash: z.string(),
  source_dataset_id: z.string().nullable(),
  source_version: z.number().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
  summary: z
    .object({ n_cases: z.number(), partitions: z.record(z.string(), z.number()), issues: z.record(z.string(), z.number()) })
    .optional(),
});
export type DatasetRecord = z.infer<typeof DatasetRecord>;
export const DatasetPage = pageOf(DatasetRecord);

export const RowError = z.object({ row: z.number().nullish(), field: z.string().nullish(), message: z.string() });
export const DatasetImportResult = DatasetRecord.extend({
  warnings: z.array(z.string()),
  skipped_rows: z.number(),
  row_errors: z.array(RowError),
});
export type DatasetImportResult = z.infer<typeof DatasetImportResult>;

export const DATASET_FORMATS = ["csv", "json", "jsonl"] as const;
export type DatasetFormat = (typeof DATASET_FORMATS)[number];
/** Body of POST /api/datasets/import (content travels in the JSON body; ≤ 10 MiB, ≤ 20 000 rows). */
export const DatasetImport = z.object({
  name: z.string().trim().min(1, "Name is required").max(200),
  description: z.string().max(2000),
  tags: z.array(z.string()).max(50),
  format: z.enum(DATASET_FORMATS),
  content: z.string().min(1, "Paste or choose the dataset content"),
  partitioning: z.enum(["auto", "from_data"]).optional(),
  on_error: z.enum(["reject", "skip"]),
});
export type DatasetImport = z.infer<typeof DatasetImport>;
/** Body of POST /api/datasets (cases as JSON objects). */
export const DatasetCreate = z.object({
  name: z.string().trim().min(1, "Name is required").max(200),
  description: z.string().max(2000),
  tags: z.array(z.string()).max(50),
  cases: z.array(z.record(z.string(), z.unknown())).min(1, "Provide at least one case"),
  partitioning: z.enum(["auto", "from_data"]).optional(),
  on_error: z.enum(["reject", "skip"]),
});
export type DatasetCreate = z.infer<typeof DatasetCreate>;

export const DatasetQuality = z.object({
  dataset_id: z.string(),
  version: z.number(),
  n_cases: z.number(),
  category_distribution: z.record(z.string(), z.number()),
  issues: z.array(QualityIssue),
  n_errors: z.number(),
  n_warnings: z.number(),
  leakage: z.object({
    clean: z.boolean(),
    near_duplicate_scan_skipped: z.boolean(),
    threshold: z.number(),
    findings: z.array(z.unknown()),
  }),
  holdout_ids_hidden: z.boolean(),
});
export type DatasetQuality = z.infer<typeof DatasetQuality>;

export const DatasetVersions = z.object({
  total: z.number(),
  items: z.array(z.object({ version: z.number(), content_hash: z.string(), note: z.string(), source: z.string(), created_at: z.string() })),
});

export const DatasetCase = z.object({
  id: z.string(),
  question: z.string(),
  expected_answer: z.string().nullish(),
  expected_document_ids: z.array(z.string()).optional(),
  tags: z.array(z.string()).optional(),
  partition: z.string().nullish(),
  metadata: z.record(z.string(), z.unknown()).optional(),
});
export type DatasetCase = z.infer<typeof DatasetCase>;
export const DatasetCasePage = pageOf(DatasetCase).extend({
  version: z.number().optional(),
  holdout_hidden: z.boolean().optional(),
  n_holdout_cases_hidden: z.number().optional(),
});
export type DatasetCasePage = z.infer<typeof DatasetCasePage>;
