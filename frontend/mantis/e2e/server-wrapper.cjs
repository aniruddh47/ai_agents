const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn, spawnSync } = require("node:child_process");

const kind = process.argv[2];
const root = path.resolve(__dirname, "..", "..", "..");
const frontend = path.join(root, "frontend", "mantis");
const definitions = {
  backend: {
    port: "8013",
    executable: path.join(root, ".venv", "Scripts", "python.exe"),
    args: ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8013"],
    cwd: root,
  },
  frontend: {
    port: "5180",
    executable: process.platform === "win32" ? "node.exe" : process.execPath,
    args: [path.join(frontend, "node_modules", "vite", "bin", "vite.js"), "--host", "127.0.0.1", "--port", "5180"],
    cwd: frontend,
  },
};
const definition = definitions[kind];
if (!definition) throw new Error(`Unknown test server: ${kind}`);

const pidFile = path.join(os.tmpdir(), `mantis-playwright-${definition.port}.pid`);
const child = spawn(definition.executable, definition.args, {
  cwd: definition.cwd,
  env: { ...process.env, ...(kind === "frontend" ? { VITE_BACKEND_URL: "http://127.0.0.1:8013" } : {}) },
  stdio: "inherit",
  windowsHide: true,
});
fs.writeFileSync(pidFile, JSON.stringify({ pid: child.pid, port: definition.port, executable: definition.executable, script: definition.args[0] ?? "" }), "utf8");

let stopping = false;
function stop() {
  if (stopping || child.exitCode !== null) return;
  stopping = true;
  if (process.platform === "win32" && child.pid) {
    spawnSync("taskkill.exe", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore", windowsHide: true });
  } else {
    child.kill("SIGTERM");
  }
}
process.on("SIGINT", stop);
process.on("SIGTERM", stop);
child.on("exit", (code, signal) => {
  try { fs.unlinkSync(pidFile); } catch { /* already cleaned */ }
  process.exitCode = code ?? (signal ? 1 : 0);
});
