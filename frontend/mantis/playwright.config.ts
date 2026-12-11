import { defineConfig } from "@playwright/test";
import path from "node:path";

const root = path.resolve(process.cwd(), "..", "..");
const frontend = path.join(root, "frontend", "mantis");

export default defineConfig({
  testDir: "./e2e",
  timeout: 45_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  globalTeardown: "./e2e/globalTeardown.ts",
  reporter: [["list"], ["html", { outputFolder: "playwright-report", open: "never" }]],
  use: {
    baseURL: "http://127.0.0.1:5180",
    browserName: "chromium",
    headless: true,
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    video: "retain-on-failure",
  },
  webServer: [
    {
      command: "node.exe frontend/mantis/e2e/server-wrapper.cjs backend",
      cwd: root,
      url: "http://127.0.0.1:8013/health",
      timeout: 120_000,
      reuseExistingServer: false,
      gracefulShutdown: { signal: "SIGINT", timeout: 5_000 },
    },
    {
      command: "node.exe e2e/server-wrapper.cjs frontend",
      cwd: frontend,
      env: { ...process.env, VITE_BACKEND_URL: "http://127.0.0.1:8013" },
      url: "http://127.0.0.1:5180/",
      timeout: 120_000,
      reuseExistingServer: false,
      gracefulShutdown: { signal: "SIGINT", timeout: 5_000 },
    },
  ],
});
