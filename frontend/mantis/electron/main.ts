import electron = require("electron");
import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { request as httpRequest } from "node:http";
import path from "node:path";

const { app, BrowserWindow, dialog, ipcMain } = electron;

const currentDirectory = __dirname;
let mainWindow: electron.BrowserWindow | null = null;
let backendProcess: ChildProcess | null = null;
let ownsBackendProcess = false;
const backendPort = 8001;
const projectRoot = path.resolve(currentDirectory, "../../..");

function pythonExecutable(): string {
  const candidate = path.join(projectRoot, ".venv", "Scripts", "python.exe");
  if (!existsSync(candidate)) throw new Error(`Python 3.12 virtual environment not found at ${candidate}`);
  return candidate;
}

function wait(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

function isBackendHealthy(): Promise<boolean> {
  return new Promise((resolve) => {
    const request = httpRequest(`http://127.0.0.1:${backendPort}/api/v1/development/health`, { timeout: 1200 }, (response) => {
      response.resume();
      resolve(response.statusCode === 200);
    });
    request.on("error", () => resolve(false));
    request.on("timeout", () => { request.destroy(); resolve(false); });
    request.end();
  });
}

async function startBackend(): Promise<void> {
  if (await isBackendHealthy()) return;
  backendProcess = spawn(
    pythonExecutable(),
    ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", String(backendPort)],
    {
      cwd: projectRoot,
      env: { ...process.env, PYTHONUNBUFFERED: "1" },
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
    },
  );
  ownsBackendProcess = true;
  backendProcess.stdout?.on("data", (data: Buffer) => console.log(`[backend] ${data.toString().trimEnd()}`));
  backendProcess.stderr?.on("data", (data: Buffer) => console.error(`[backend] ${data.toString().trimEnd()}`));
  for (let attempt = 0; attempt < 60; attempt += 1) {
    if (await isBackendHealthy()) return;
    if (backendProcess.exitCode !== null) break;
    await wait(250);
  }
  throw new Error(`FastAPI backend did not become healthy on port ${backendPort}. Check the .venv and backend logs.`);
}

function stopBackend(): void {
  if (!backendProcess || !ownsBackendProcess || backendProcess.pid === undefined) return;
  if (process.platform === "win32") {
    spawn("taskkill", ["/pid", String(backendProcess.pid), "/T", "/F"], { stdio: "ignore", windowsHide: true });
  } else {
    backendProcess.kill("SIGTERM");
  }
  backendProcess = null;
  ownsBackendProcess = false;
}

function createWindow(): void {
  mainWindow = new BrowserWindow({
    width: 1500,
    height: 950,
    minWidth: 1050,
    minHeight: 650,
    backgroundColor: "#101412",
    title: "Mantis",
    webPreferences: {
      preload: path.join(currentDirectory, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  if (process.env.MANTIS_DEV === "1") {
    void mainWindow.loadURL(process.env.MANTIS_DEV_URL ?? "http://127.0.0.1:5173");
  } else {
    void mainWindow.loadFile(path.join(currentDirectory, "../dist/index.html"));
  }
  mainWindow.on("closed", () => { mainWindow = null; });
}

ipcMain.handle("workspace:select", async () => {
  const result = await dialog.showOpenDialog({ properties: ["openDirectory"] });
  return result.canceled ? null : result.filePaths[0] ?? null;
});

ipcMain.handle("window:new", async () => {
  await startBackend();
  createWindow();
});

ipcMain.handle("app:platform", () => process.platform);

app.whenReady().then(() => {
  void startBackend().then(() => {
    createWindow();
    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow();
    });
  }).catch((error: unknown) => {
    const message = error instanceof Error ? error.message : "Mantis could not start the backend.";
    dialog.showErrorBox("Mantis startup failed", message);
    stopBackend();
    app.quit();
  });
});

app.on("window-all-closed", () => {
  stopBackend();
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", () => stopBackend());
