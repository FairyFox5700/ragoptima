import { render, type RenderResult } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
import { Providers, makeQueryClient } from "@/components/providers";
import type { ApiClient } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { ParameterList } from "@/lib/api/schemas";
import { fx } from "./fixtures";

/** A client whose every endpoint resolves with the recorded real-backend payloads. Override per test. */
export function mockClient(over: Partial<Record<keyof ApiClient, unknown>> = {}): ApiClient {
  const ok = <T,>(v: T) => vi.fn(async () => structuredClone(v));
  const reject = (e: ApiError) =>
    vi.fn(async () => {
      throw e;
    });
  const base = {
    baseUrl: "http://backend.test",
    health: ok(fx.health),
    capabilities: ok(fx.capabilities),
    parameters: ok(fx.parameters),
    validateConfig: ok(fx.validateOk),
    datasetStatistics: ok(fx.datasetStats),
    runBaseline: ok(fx.baselineRun),
    evaluations: ok(fx.evaluations),
    startOptimization: ok(fx.start),
    study: ok(fx.study),
    trials: ok(fx.trials),
    bestTrials: ok(fx.best),
    pareto: ok(fx.pareto),
    comparison: ok(fx.comparison),
    report: ok(fx.report),
    exportConfig: ok(fx.exportResult),
    // ---- studies list: by default behave like a backend that does not have GET /api/studies yet
    studies: reject(missingRoute()),
    // ---- applications / connectors
    connectorTypes: ok(fx.connectorTypes),
    validateConnector: ok(fx.connectorValidateOk),
    applications: ok(fx.applicationsList),
    createApplication: ok(fx.applicationCreated),
    deleteApplication: ok(null),
    testConnection: ok(fx.applicationTestConnection),
    applicationCapabilities: ok(fx.applicationCapabilities),
    previewRequest: ok(fx.applicationPreviewRequest),
    // ---- parameters / configurations
    parameterList: ok(ParameterList.parse(fx.parametersCustom)),
    createParameter: ok(fx.parameterCreated),
    deleteParameter: ok(null),
    constraints: ok(fx.constraints),
    configurations: ok(fx.configurationsList),
    createConfiguration: ok(fx.configurationCreated),
    deriveConfiguration: ok(fx.configurationDerived),
    configurationHistory: ok(fx.configurationHistory),
    configurationDiff: ok(fx.configurationDiff),
    // ---- search spaces
    searchSpaces: ok(fx.searchSpacesList),
    searchSpace: ok(fx.searchSpacesList.items[0]),
    searchSpaceVersions: ok(fx.searchSpaceVersions),
    createSearchSpace: ok(fx.searchSpaceCreated),
    deleteSearchSpace: ok(null),
    validateSearchSpace: ok(fx.searchSpaceValidate),
    // ---- datasets
    datasets: ok(fx.datasetsList),
    dataset: ok(fx.datasetGet),
    importDataset: ok(fx.datasetImport),
    createDataset: ok(fx.datasetImport),
    deleteDataset: ok(null),
    datasetStats: vi.fn(async (id: string) => structuredClone(id === "demo" ? fx.datasetDemoStatistics : fx.datasetStatistics)),
    datasetQuality: ok(fx.datasetQuality),
    datasetVersions: ok(fx.datasetVersions),
    datasetCases: ok(fx.datasetCases),
    // ---- jobs
    submitJob: ok(fx.jobQueued),
    jobs: ok(fx.jobsList),
    job: ok(fx.jobPaused),
    pauseJob: ok(fx.jobPausing),
    resumeJob: ok(fx.jobQueued),
    cancelJob: ok(fx.jobCancelled),
    // ---- analytics
    parameterImportance: ok(fx.anImportance),
    sensitivity: ok(fx.anSensitivity),
    recommendations: ok(fx.anRecommendations),
    createComparison: ok(fx.comparisonCreated),
    comparisons: ok(fx.comparisonsList),
    comparisonById: ok(fx.comparisonCreated),
    generateReportAnalytics: ok(fx.anReport),
    reportAnalytics: reject(new ApiError({ kind: "http", status: 404, code: "not_found", message: "no analytics report for this study" })),
  };
  return { ...base, ...over } as unknown as ApiClient;
}

export function networkDown(): ApiError {
  return new ApiError({ kind: "network", message: "Cannot reach the RAGOptima API at http://backend.test." });
}

/** FastAPI's unmatched-route 404: what a backend without the endpoint answers. */
export function missingRoute(): ApiError {
  return new ApiError({ kind: "http", status: 404, code: "not_found", message: "Not Found" });
}

export function httpError(status: number, code: string, message: string): ApiError {
  return new ApiError({ kind: "http", status, code, message });
}

export function renderApp(ui: ReactElement, client: ApiClient = mockClient()): RenderResult & { client: ApiClient } {
  const res = render(
    <Providers client={client} queryClient={makeQueryClient({ retry: false })}>
      {ui}
    </Providers>,
  );
  return Object.assign(res, { client });
}
