import electron = require("electron");
import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { request as httpRequest } from "node:http";
import path from "node:path";

const { app, BrowserWindow, dialog, ipcMain, shell } = electron;

const currentDirectory = __dirname;
let mainWindow: electron.BrowserWindow | null = null;
let backendProcess: ChildProcess | null = null;
let ownsBackendProcess = false;
let sessionToken: string | null = null;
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

function readBackendSessionToken(): Promise<string> {
  return new Promise((resolve, reject) => {
    const request = httpRequest(`http://127.0.0.1:${backendPort}/api/v1/session`, { headers: { Origin: `http://127.0.0.1:${backendPort}` }, timeout: 1200 }, (response) => {
      let body = "";
      response.setEncoding("utf8");
      response.on("data", (chunk: string) => { body += chunk; });
      response.on("end", () => {
        try {
          const token = (JSON.parse(body) as { token?: string }).token;
          if (response.statusCode !== 200 || !token) reject(new Error(`${app.getName()} session token was not provided.`));
          else resolve(token);
        } catch (error) { reject(error); }
      });
    });
    request.on("error", reject);
    request.on("timeout", () => { request.destroy(); reject(new Error(`Timed out while obtaining the ${app.getName()} session token.`)); });
    request.end();
  });
}

async function startBackend(): Promise<void> {
  if (await isBackendHealthy()) { sessionToken = await readBackendSessionToken(); return; }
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
    if (await isBackendHealthy()) { sessionToken = await readBackendSessionToken(); return; }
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
    backgroundColor: "white",
    title: app.getName(),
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
    void mainWindow.loadURL(`http://127.0.0.1:${backendPort}/`);
  }
  mainWindow.webContents.setWindowOpenHandler(({ url }: { url: string }) => {
    if (/^https?:\/\//i.test(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
  mainWindow.webContents.on("will-navigate", (event: electron.Event, url: string) => {
    const allowed = process.env.MANTIS_DEV === "1" ? (process.env.MANTIS_DEV_URL ?? "http://127.0.0.1:5173") : `http://127.0.0.1:${backendPort}/`;
    if (!url.startsWith(allowed)) {
      event.preventDefault();
      if (/^https?:\/\//i.test(url)) void shell.openExternal(url);
    }
  });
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
ipcMain.handle("session:token", async () => {
  // Refresh after an externally restarted backend rather than returning the
  // token cached during Electron startup.
  try { sessionToken = await readBackendSessionToken(); } catch { /* Keep the last known token while the backend is restarting. */ }
  return sessionToken;
});
ipcMain.on("window:title", (_event, title: unknown) => {
  if (mainWindow && typeof title === "string") mainWindow.setTitle(title.slice(0, 200));
});

app.whenReady().then(() => {
  void startBackend().then(() => {
    createWindow();
    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow();
    });
  }).catch((error: unknown) => {
    const message = error instanceof Error ? error.message : `${app.getName()} could not start the backend.`;
    dialog.showErrorBox(`${app.getName()} startup failed`, message);
    stopBackend();
    app.quit();
  });
});

app.on("window-all-closed", () => {
  stopBackend();
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", () => stopBackend());
