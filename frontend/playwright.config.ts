import os from "os";
import path from "path";
import { defineConfig, devices } from "@playwright/test";

const frontendDir = __dirname;
const repoRoot = path.resolve(frontendDir, "..");

const apiPort = process.env.E2E_API_PORT || "18000";
const webPort = process.env.E2E_WEB_PORT || "13000";
const apiBaseUrl = `http://127.0.0.1:${apiPort}`;
const webBaseUrl = `http://127.0.0.1:${webPort}`;

const e2eWorkspace =
  process.env.E2E_WORKSPACE ||
  path.join(os.tmpdir(), "ai-novel-e2e-smoke");

const pythonBin =
  process.env.E2E_PYTHON ||
  (process.platform === "win32" ? "python" : "python3");

const seedScript = path.join(frontendDir, "e2e", "seed_smoke_workspace.py");
const skipWebServer = process.env.E2E_SKIP_WEBSERVER === "1";

const nextCommand =
  process.env.E2E_USE_NEXT_START === "1"
    ? `npx next start --hostname 127.0.0.1 --port ${webPort}`
    : `npx next dev --hostname 127.0.0.1 --port ${webPort}`;

export default defineConfig({
  testDir: "./e2e",
  testMatch: /smoke\.spec\.ts$/,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  timeout: 45_000,
  expect: {
    timeout: 15_000,
  },
  reporter: process.env.CI ? "github" : "list",
  use: {
    baseURL: webBaseUrl,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: skipWebServer
    ? undefined
    : [
        {
          command: `"${pythonBin}" "${seedScript}" "${e2eWorkspace}" && "${pythonBin}" -m src.api.app`,
          cwd: repoRoot,
          url: `${apiBaseUrl}/api/health`,
          reuseExistingServer: false,
          timeout: 60_000,
          env: {
            ...process.env,
            API_HOST: "127.0.0.1",
            API_PORT: apiPort,
            API_WORKSPACE: e2eWorkspace,
            AI_NOVEL_USAGE_DB: path.join(e2eWorkspace, "usage.db"),
            HOME: e2eWorkspace,
            PYTHONUNBUFFERED: "1",
          },
        },
        {
          command: nextCommand,
          cwd: frontendDir,
          url: webBaseUrl,
          reuseExistingServer: false,
          timeout: 120_000,
          env: {
            ...process.env,
            NEXT_PUBLIC_API_BASE_URL: apiBaseUrl,
            PORT: webPort,
            HOSTNAME: "127.0.0.1",
          },
        },
      ],
});
