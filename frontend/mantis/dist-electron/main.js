"use strict";
var __importDefault = (this && this.__importDefault) || function (mod) {
    return (mod && mod.__esModule) ? mod : { "default": mod };
};
Object.defineProperty(exports, "__esModule", { value: true });
const electron = require("electron");
const node_child_process_1 = require("node:child_process");
const node_fs_1 = require("node:fs");
const node_http_1 = require("node:http");
const node_path_1 = __importDefault(require("node:path"));
const { app, BrowserWindow, dialog, ipcMain, shell } = electron;
const currentDirectory = __dirname;
let mainWindow = null;
let backendProcess = null;
let ownsBackendProcess = false;
let sessionToken = null;
const backendPort = 8001;
const projectRoot = node_path_1.default.resolve(currentDirectory, "../../..");
function pythonExecutable() {
    const candidate = node_path_1.default.join(projectRoot, ".venv", "Scripts", "python.exe");
    if (!(0, node_fs_1.existsSync)(candidate))
        throw new Error(`Python 3.12 virtual environment not found at ${candidate}`);
    return candidate;
}
function wait(milliseconds) {
    return new Promise((resolve) => setTimeout(resolve, milliseconds));
}
function isBackendHealthy() {
    return new Promise((resolve) => {
        const request = (0, node_http_1.request)(`http://127.0.0.1:${backendPort}/api/v1/development/health`, { timeout: 1200 }, (response) => {
            response.resume();
            resolve(response.statusCode === 200);
        });
        request.on("error", () => resolve(false));
        request.on("timeout", () => { request.destroy(); resolve(false); });
        request.end();
    });
}
function readBackendSessionToken() {
    return new Promise((resolve, reject) => {
        const request = (0, node_http_1.request)(`http://127.0.0.1:${backendPort}/api/v1/session`, { headers: { Origin: `http://127.0.0.1:${backendPort}` }, timeout: 1200 }, (response) => {
            let body = "";
            response.setEncoding("utf8");
            response.on("data", (chunk) => { body += chunk; });
            response.on("end", () => {
                try {
                    const token = JSON.parse(body).token;
                    if (response.statusCode !== 200 || !token)
                        reject(new Error(`${app.getName()} session token was not provided.`));
                    else
                        resolve(token);
                }
                catch (error) {
                    reject(error);
                }
            });
        });
        request.on("error", reject);
        request.on("timeout", () => { request.destroy(); reject(new Error(`Timed out while obtaining the ${app.getName()} session token.`)); });
        request.end();
    });
}
async function startBackend() {
    if (await isBackendHealthy()) {
        sessionToken = await readBackendSessionToken();
        return;
    }
    backendProcess = (0, node_child_process_1.spawn)(pythonExecutable(), ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", String(backendPort)], {
        cwd: projectRoot,
        env: { ...process.env, PYTHONUNBUFFERED: "1" },
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
    });
    ownsBackendProcess = true;
    backendProcess.stdout?.on("data", (data) => console.log(`[backend] ${data.toString().trimEnd()}`));
    backendProcess.stderr?.on("data", (data) => console.error(`[backend] ${data.toString().trimEnd()}`));
    for (let attempt = 0; attempt < 60; attempt += 1) {
        if (await isBackendHealthy()) {
            sessionToken = await readBackendSessionToken();
            return;
        }
        if (backendProcess.exitCode !== null)
            break;
        await wait(250);
    }
    throw new Error(`FastAPI backend did not become healthy on port ${backendPort}. Check the .venv and backend logs.`);
}
function stopBackend() {
    if (!backendProcess || !ownsBackendProcess || backendProcess.pid === undefined)
        return;
    if (process.platform === "win32") {
        (0, node_child_process_1.spawn)("taskkill", ["/pid", String(backendProcess.pid), "/T", "/F"], { stdio: "ignore", windowsHide: true });
    }
    else {
        backendProcess.kill("SIGTERM");
    }
    backendProcess = null;
    ownsBackendProcess = false;
}
function createWindow() {
    mainWindow = new BrowserWindow({
        width: 1500,
        height: 950,
        minWidth: 1050,
        minHeight: 650,
        backgroundColor: "white",
        title: app.getName(),
        webPreferences: {
            preload: node_path_1.default.join(currentDirectory, "preload.js"),
            contextIsolation: true,
            nodeIntegration: false,
            sandbox: true,
        },
    });
    if (process.env.MANTIS_DEV === "1") {
        void mainWindow.loadURL(process.env.MANTIS_DEV_URL ?? "http://127.0.0.1:5173");
    }
    else {
        void mainWindow.loadURL(`http://127.0.0.1:${backendPort}/`);
    }
    mainWindow.webContents.setWindowOpenHandler(({ url }) => {
        if (/^https?:\/\//i.test(url))
            void shell.openExternal(url);
        return { action: "deny" };
    });
    mainWindow.webContents.on("will-navigate", (event, url) => {
        const allowed = process.env.MANTIS_DEV === "1" ? (process.env.MANTIS_DEV_URL ?? "http://127.0.0.1:5173") : `http://127.0.0.1:${backendPort}/`;
        if (!url.startsWith(allowed)) {
            event.preventDefault();
            if (/^https?:\/\//i.test(url))
                void shell.openExternal(url);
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
ipcMain.handle("session:token", () => sessionToken);
ipcMain.on("window:title", (_event, title) => {
    if (mainWindow && typeof title === "string")
        mainWindow.setTitle(title.slice(0, 200));
});
app.whenReady().then(() => {
    void startBackend().then(() => {
        createWindow();
        app.on("activate", () => {
            if (BrowserWindow.getAllWindows().length === 0)
                createWindow();
        });
    }).catch((error) => {
        const message = error instanceof Error ? error.message : `${app.getName()} could not start the backend.`;
        dialog.showErrorBox(`${app.getName()} startup failed`, message);
        stopBackend();
        app.quit();
    });
});
app.on("window-all-closed", () => {
    stopBackend();
    if (process.platform !== "darwin")
        app.quit();
});
app.on("before-quit", () => stopBackend());
