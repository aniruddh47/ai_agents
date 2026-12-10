import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type { FullConfig } from "@playwright/test";

/**
 * Stop only the processes started by this Playwright config.
 *
 * The test servers use dedicated ports so this cleanup never inspects or
 * terminates the normal development ports (5173 and 8001).
 */
export default async function globalTeardown(config: FullConfig): Promise<void> {
  if (process.platform !== "win32") return;
  console.log("[Playwright] Cleaning test servers on ports 5180 and 8013");

  const root = path.resolve(config.rootDir, "..", "..");
  const backendPython = path.resolve(root, ".venv", "Scripts", "python.exe");
  const viteScript = path.resolve(root, "frontend", "mantis", "node_modules", "vite", "bin", "vite.js");
  const pidFiles = [
    { file: path.join(os.tmpdir(), "mantis-playwright-8013.pid"), port: 8013, executable: backendPython, script: "" },
    { file: path.join(os.tmpdir(), "mantis-playwright-5180.pid"), port: 5180, executable: process.execPath, script: viteScript },
  ];
  for (const entry of pidFiles) {
    try {
      const record = JSON.parse(fs.readFileSync(entry.file, "utf8")) as { pid?: number; port?: string; executable?: string; script?: string };
      if (record.pid && record.port === String(entry.port) && record.executable?.toLowerCase() === entry.executable.toLowerCase() && (!entry.script || record.script === entry.script)) {
        execFileSync("taskkill.exe", ["/PID", String(record.pid), "/T", "/F"], { stdio: "ignore", windowsHide: true });
      }
    } catch {
      // The wrapper may already have cleaned up its PID file.
    } finally {
      try { fs.unlinkSync(entry.file); } catch { /* already removed */ }
    }
  }
}
