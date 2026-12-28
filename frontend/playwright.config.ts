import { defineConfig, devices } from "@playwright/test";

/**
 * Isolated frontend smoke tests: the backend is MOCKED at the network layer with payloads recorded
 * from the real backend (e2e/fixtures). Production builds never use this; they point at NEXT_PUBLIC_API_URL.
 * Live tests against a real backend live in playwright.live.config.ts.
 */
export const MOCK_API = "http://mock-backend.test:8000";
const PORT = Number(process.env.E2E_PORT ?? 3200);
const executablePath = process.env.PW_CHROMIUM_PATH || undefined; // optional: reuse an already-installed Chromium

export default defineConfig({
  testDir: "./e2e",
  testMatch: /.*\.spec\.ts/,
  testIgnore: /live(-targets)?\/.*/,
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"], ["html", { open: "never" }]],
  timeout: 60_000,
  expect: { timeout: 20_000 },
  use: { baseURL: `http://127.0.0.1:${PORT}`, trace: "retain-on-failure", launchOptions: { executablePath } },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 }, launchOptions: { executablePath } } },
    { name: "mobile-320", use: { ...devices["Pixel 5"], viewport: { width: 320, height: 640 }, launchOptions: { executablePath } } },
  ],
  webServer: {
    command: `npx next build && npx next start -p ${PORT}`,
    url: `http://127.0.0.1:${PORT}`,
    reuseExistingServer: !process.env.CI,
    timeout: 420_000,
    env: { NEXT_DIST_DIR: ".next-e2e", NEXT_PUBLIC_API_URL: MOCK_API, NEXT_TELEMETRY_DISABLED: "1" },
  },
});
