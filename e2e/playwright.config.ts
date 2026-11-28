import { defineConfig, devices } from "@playwright/test";
import path from "node:path";

// Isolated browser regression harness. The backend runs on its own test port
// with a temporary database and FakeProvider; the dashboard is a normal Next
// dev server told to talk to that port through NEXT_PUBLIC_BACKEND_URL.
//
// Ports are deliberately not 3000: a normal developer machine may already run
// an unrelated dashboard on 127.0.0.1:3000. This suite owns 13000 (frontend)
// and 18000 (test backend) and refuses to reuse anything already listening.
const repoRoot = path.resolve(__dirname, "..");
const backendDir = path.join(repoRoot, "backend");
const frontendDir = path.join(repoRoot, "frontend");
const venvPython = path.join(backendDir, ".venv", "bin", "python");

const BACKEND_PORT = 18000;
const FRONTEND_PORT = 13000;
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
const FRONTEND_URL = `http://127.0.0.1:${FRONTEND_PORT}`;

// dashboard.spec.ts reads these when it creates its own browser context, so
// they must be visible in the test process (the Playwright config is loaded in
// that process before the spec modules are imported).
process.env.E2E_FRONTEND_URL = FRONTEND_URL;
process.env.E2E_BACKEND_URL = BACKEND_URL;

export default defineConfig({
  testDir: ".",
  testMatch: "**/*.spec.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  outputDir: "test-results",
  // The list reporter prints to stdout only (it writes no log file). The HTML
  // report is written to e2e/playwright-report/ so `npm run test:report` works
  // without launching a browser: open is always "never".
  reporter: [
    ["list"],
    ["html", { outputFolder: "playwright-report", open: "never" }],
  ],
  use: {
    baseURL: FRONTEND_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } },
    },
  ],
  webServer: [
    {
      command: `"${venvPython}" serve_test_backend.py`,
      cwd: __dirname,
      url: `${BACKEND_URL}/health`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        ...process.env,
        // The disposable test app trusts only 127.0.0.1:3000 by default. This
        // adds exactly the frontend origin above, never the real backend.
        E2E_EXTRA_ORIGIN: FRONTEND_URL,
      },
      stdout: "pipe",
      stderr: "pipe",
    },
    {
      command: `npm run dev -- --port ${FRONTEND_PORT}`,
      cwd: frontendDir,
      url: FRONTEND_URL,
      reuseExistingServer: false,
      timeout: 180_000,
      env: {
        ...process.env,
        NEXT_PUBLIC_BACKEND_URL: BACKEND_URL,
        NEXT_TELEMETRY_DISABLED: "1",
      },
      stdout: "pipe",
      stderr: "pipe",
    },
  ],
});
