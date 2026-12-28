import { render, type RenderResult } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
import { Providers, makeQueryClient } from "@/components/providers";
import type { ApiClient } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { fx } from "./fixtures";

/** A client whose every endpoint resolves with the recorded real-backend payloads. Override per test. */
export function mockClient(over: Partial<Record<keyof ApiClient, unknown>> = {}): ApiClient {
  const ok = <T,>(v: T) => vi.fn(async () => structuredClone(v));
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
  };
  return { ...base, ...over } as unknown as ApiClient;
}

export function networkDown(): ApiError {
  return new ApiError({ kind: "network", message: "Cannot reach the RAGOptima API at http://backend.test." });
}

export function renderApp(ui: ReactElement, client: ApiClient = mockClient()): RenderResult & { client: ApiClient } {
  const res = render(
    <Providers client={client} queryClient={makeQueryClient({ retry: false })}>
      {ui}
    </Providers>,
  );
  return Object.assign(res, { client });
}
