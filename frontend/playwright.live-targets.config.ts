import { defineConfig, devices } from "@playwright/test";

/**
 * LIVE smoke for registered targets: the CURRENT backend (`ragoptima serve`) + the production Next build behind the
 * same-origin /backend proxy + a local fake black-box RAG (e2e/live-targets/fake-rag.mjs). Nothing is mocked.
 * The studies are tiny (2 trials against a local fake): no long optimization is launched.
 *
 *   RAGOPTIMA_BIN     path to the `ragoptima` executable (default: `ragoptima` on PATH)
 *   RAGOPTIMA_SRC     optional path to the backend `src/` directory to import (e.g. <repo>/src of main)
 *   PW_CHROMIUM_PATH  optional Chromium executable to reuse
 *
 *   npx playwright test -c playwright.live-targets.config.ts
 */
const API_PORT = Number(process.env.LIVE_API_PORT ?? 8790);
const WEB_PORT = Number(process.env.LIVE_WEB_PORT ?? 3310);
const FAKE_PORT = Number(process.env.FAKE_RAG_PORT ?? 8791);
const executablePath = process.env.PW_CHROMIUM_PATH || undefined;
const bin = process.env.RAGOPTIMA_BIN ?? "ragoptima";
const dataDir = process.env.LIVE_DATA_DIR ?? "./.live-data-targets";

export default defineConfig({
  testDir: "./e2e/live-targets",
  testMatch: /.*\.spec\.ts/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  timeout: 240_000,
  expect: { timeout: 30_000 },
  use: { baseURL: `http://127.0.0.1:${WEB_PORT}`, trace: "retain-on-failure", launchOptions: { executablePath } },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 }, launchOptions: { executablePath } } },
    { name: "mobile-320", use: { ...devices["Pixel 5"], viewport: { width: 320, height: 640 }, launchOptions: { executablePath } } },
  ],
  webServer: [
    {
      command: `node e2e/live-targets/fake-rag.mjs`,
      url: `http://127.0.0.1:${FAKE_PORT}/api/health`,
      reuseExistingServer: false,
      timeout: 30_000,
      env: { FAKE_RAG_PORT: String(FAKE_PORT) },
    },
    {
      command: `${bin} serve --port ${API_PORT} --data-dir ${dataDir}`,
      url: `http://127.0.0.1:${API_PORT}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        ...(process.env.RAGOPTIMA_SRC ? { PYTHONPATH: process.env.RAGOPTIMA_SRC } : {}),
        PYTHONDONTWRITEBYTECODE: "1",
        // the fake RAG is a loopback http server: allow it explicitly (server-side egress policy)
        RAGOPTIMA_EGRESS_ALLOW_PRIVATE_NETWORKS: "true",
        RAGOPTIMA_EGRESS_ALLOW_INSECURE_HTTP: "true",
        RAGOPTIMA_EXECUTION_BACKEND: "thread",
      },
    },
    {
      command: `npx next build && npx next start -p ${WEB_PORT}`,
      url: `http://127.0.0.1:${WEB_PORT}`,
      reuseExistingServer: false,
      timeout: 480_000,
      env: {
        NEXT_DIST_DIR: ".next-live-targets",
        NEXT_PUBLIC_API_URL: "/backend",
        API_PROXY_TARGET: `http://127.0.0.1:${API_PORT}`,
        NEXT_TELEMETRY_DISABLED: "1",
      },
    },
  ],
});
