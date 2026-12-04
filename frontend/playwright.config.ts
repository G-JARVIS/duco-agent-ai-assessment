import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { defineConfig } from "@playwright/test";

const backendUrl = "http://127.0.0.1:8001";
const frontendUrl = "http://127.0.0.1:5174";
const frontendRoot = process.cwd();

export default defineConfig({
  testDir: "./tests/e2e",
  timeout: 180_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: frontendUrl,
    acceptDownloads: true,
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: "python -m uvicorn app.main:app --host 127.0.0.1 --port 8001",
      cwd: resolve(frontendRoot, "..", "backend"),
      url: `${backendUrl}/health`,
      timeout: 120_000,
      reuseExistingServer: false,
      env: {
        DUCO_DATABASE_PATH: join(tmpdir(), `duco-playwright-${process.pid}.sqlite3`),
        DUCO_CORS_ORIGINS: frontendUrl,
        DUCO_LOG_LEVEL: "WARNING",
      },
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --port 5174",
      cwd: frontendRoot,
      url: frontendUrl,
      timeout: 60_000,
      reuseExistingServer: false,
      env: {
        VITE_API_BASE_URL: backendUrl,
      },
    },
  ],
});
