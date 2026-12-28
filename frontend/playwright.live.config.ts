import { defineConfig, devices } from "@playwright/test";

/**
 * LIVE end-to-end: real `ragoptima serve` + the production Next build, wired through the same-origin
 * /backend proxy (the milestone-1 backend has no CORS middleware). Nothing is mocked.
 *
 *   RAGOPTIMA_BIN   path to the `ragoptima` executable (default: `ragoptima` on PATH)
 *   PW_CHROMIUM_PATH optional Chromium executable to reuse
 */
const API_PORT = Number(process.env.LIVE_API_PORT ?? 8780);
const WEB_PORT = Number(process.env.LIVE_WEB_PORT ?? 3300);
const executablePath = process.env.PW_CHROMIUM_PATH || undefined;
const bin = process.env.RAGOPTIMA_BIN ?? "ragoptima";
const dataDir = process.env.LIVE_DATA_DIR ?? "./.live-data";

export default defineConfig({
  testDir: "./e2e/live",
  testMatch: /.*\.spec\.ts/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  timeout: 300_000,
  expect: { timeout: 60_000 },
  use: { baseURL: `http://127.0.0.1:${WEB_PORT}`, trace: "retain-on-failure", launchOptions: { executablePath } },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 }, launchOptions: { executablePath } } },
    { name: "mobile-320", use: { ...devices["Pixel 5"], viewport: { width: 320, height: 640 }, launchOptions: { executablePath } } },
  ],
  webServer: [
    {
      command: `${bin} serve --port ${API_PORT} --data-dir ${dataDir}`,
      url: `http://127.0.0.1:${API_PORT}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: `npx next build && npx next start -p ${WEB_PORT}`,
      url: `http://127.0.0.1:${WEB_PORT}`,
      reuseExistingServer: false,
      timeout: 480_000,
      env: {
        NEXT_DIST_DIR: ".next-live",
        NEXT_PUBLIC_API_URL: "/backend",
        API_PROXY_TARGET: `http://127.0.0.1:${API_PORT}`,
        NEXT_TELEMETRY_DISABLED: "1",
      },
    },
  ],
});
