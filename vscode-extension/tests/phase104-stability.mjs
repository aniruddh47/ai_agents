import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { promisify } from "node:util";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { build } from "esbuild";

const execFileAsync = promisify(execFile);
const extensionRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));
const repoRoot = resolve(extensionRoot, "..");
const python = join(repoRoot, ".venv", "Scripts", "python.exe");
const durationMs = Number(process.env.MANTIS_STABILITY_DURATION_MS ?? 60 * 60 * 1_000);
const resultPath = process.env.MANTIS_STABILITY_RESULT ?? join(tmpdir(), `mantis-phase104-stability-${Date.now()}.json`);

const vscodeMock = `
export class Disposable { constructor(fn = () => {}) { this.fn = fn; } dispose() { this.fn(); } }
export const workspace = { getConfiguration: () => ({ get: (key, fallback) => globalThis.__mantisConfig?.[key] ?? fallback }) };
`;

async function loadProductionModule(entryPoint) {
  const result = await build({
    entryPoints: [entryPoint], bundle: true, platform: "node", format: "esm", target: "node20", write: false, sourcemap: false,
    plugins: [{ name: "vscode-test-mock", setup(api) {
      api.onResolve({ filter: /^vscode$/ }, () => ({ path: "vscode-mock", namespace: "mock" }));
      api.onLoad({ filter: /.*/, namespace: "mock" }, () => ({ contents: vscodeMock, loader: "js" }));
    } }]
  });
  const temporary = await mkdtemp(join(tmpdir(), "mantis-phase104-module-"));
  const modulePath = join(temporary, "module.mjs");
  await writeFile(modulePath, result.outputFiles[0].text, "utf8");
  return { module: await import(`${pathToFileURL(modulePath).href}?${Date.now()}`), cleanup: () => rm(temporary, { recursive: true, force: true }) };
}

function offlineEnvironment(storagePath) {
  return {
    ...process.env,
    ANTHROPIC_LIVE_CALLS_ENABLED: "false", ALLOW_PAID_MODELS: "false", GROQ_API_KEY: "",
    ANTHROPIC_MAX_REQUEST_COST_USD: "0", ANTHROPIC_MAX_SESSION_COST_USD: "0", ANTHROPIC_MAX_DAILY_COST_USD: "0", ANTHROPIC_MAX_TOTAL_COST_USD: "0",
    ANTHROPIC_CROSS_PROVIDER_FALLBACK: "false", MANTIS_OFFLINE_MODE: "1", MANTIS_WORKER_PROVIDER: "mock",
    LOCALAPPDATA: join(storagePath, "localappdata"), MANTIS_RUN_DB_PATH: join(storagePath, "runs.sqlite3"),
  };
}

function outputCollector() { return { appendLine: () => {} }; }
function percentile(values, fraction) {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * fraction))];
}

async function processSample(pid) {
  if (process.platform !== "win32" || !pid) return undefined;
  try {
    const command = `$p=Get-Process -Id ${pid} -ErrorAction Stop; [pscustomobject]@{Pid=$p.Id;WorkingSet=$p.WorkingSet64;PrivateMemory=$p.PrivateMemorySize64;Threads=$p.Threads.Count;Handles=$p.HandleCount;CPU=$p.CPU} | ConvertTo-Json -Compress`;
    const { stdout } = await execFileAsync("powershell.exe", ["-NoLogo", "-NoProfile", "-Command", command], { windowsHide: true, timeout: 2_000 });
    return JSON.parse(stdout);
  } catch { return undefined; }
}

if (!existsSync(python)) throw new Error(`Python interpreter not found: ${python}`);
const managerBundle = await loadProductionModule(join(extensionRoot, "src", "backend", "backendManager.ts"));
const clientBundle = await loadProductionModule(join(extensionRoot, "src", "client", "mantisClient.ts"));
const { BackendManager } = managerBundle.module;
const { MantisClient } = clientBundle.module;
const storage = await mkdtemp(join(tmpdir(), "mantis-phase104-stability-"));
const workspaceA = await mkdtemp(join(tmpdir(), "mantis-phase104-workspace-a-"));
const workspaceB = await mkdtemp(join(tmpdir(), "mantis-phase104-workspace-b-"));
await mkdir(join(workspaceA, "src"), { recursive: true });
await mkdir(join(workspaceB, "src"), { recursive: true });
await writeFile(join(workspaceA, "src", "app.py"), "def app():\n    return 'a'\n", "utf8");
await writeFile(join(workspaceB, "src", "app.py"), "def app():\n    return 'b'\n", "utf8");
const previous = new Map(Object.keys({ ...offlineEnvironment(storage), MANTIS_RUNTIME_REGISTRY_PATH: "" }).map((key) => [key, process.env[key]]));
Object.assign(process.env, offlineEnvironment(storage));
process.env.MANTIS_RUNTIME_REGISTRY_PATH = join(storage, "runtime-registry.json");
globalThis.__mantisConfig = { startupTimeoutSeconds: 30, healthCheckIntervalSeconds: 0.5, healthRequestTimeoutMilliseconds: 1_000, port: 8001, offlineTestMode: true, automaticRestart: false };
const manager = new BackendManager({ extensionPath: extensionRoot, globalStorageUri: { fsPath: storage } }, outputCollector());
const client = new MantisClient(() => manager.url, outputCollector());
const healthLatencies = [];
const startedAt = Date.now();
let healthSuccess = 0;
let healthFailures = 0;
let indexStatusSuccess = 0;
let indexStatusFailures = 0;
let chatSuccess = 0;
let chatFailures = 0;
let workspaceSwitches = 0;
let resourceSamples = [];
let workspace;
let conversation;
try {
  const status = await manager.ensureStarted();
  assert.equal(status.state, "waiting");
  const connection = await client.connect();
  assert.equal(connection.health.provider, "mock");
  workspace = await client.openWorkspace(workspaceA, true);
  conversation = await client.createConversation("Phase 1.0.4 stability", workspace.workspace_id);
  let nextChatAt = Date.now();
  let nextSwitchAt = Date.now() + 5 * 60 * 1_000;
  let nextResourceAt = Date.now();
  while (Date.now() - startedAt < durationMs) {
    const requestStarted = Date.now();
    try { const result = await client.health(); assert.equal(result.provider, "mock"); healthSuccess += 1; healthLatencies.push(Date.now() - requestStarted); } catch { healthFailures += 1; }
    try { await client.indexStatus(workspace.workspace_id); indexStatusSuccess += 1; } catch { indexStatusFailures += 1; }
    if (Date.now() >= nextChatAt) {
      try {
        const chat = await client.chat({ task_id: `stability-${Date.now()}`, task: "Reply with a short stability confirmation.", mode: chatSuccess % 2 === 0 ? "ask" : "plan", workspace_id: workspace.workspace_id, conversation_id: conversation.conversation_id, model_profile: "general" });
        assert.ok(chat.answer.length > 0); chatSuccess += 1;
      } catch { chatFailures += 1; }
      nextChatAt = Date.now() + 60_000;
    }
    if (Date.now() >= nextSwitchAt) {
      const selected = workspaceSwitches % 2 === 0 ? workspaceB : workspaceA;
      workspace = await client.openWorkspace(selected, true);
      conversation = await client.createConversation("Stability workspace switch", workspace.workspace_id);
      workspaceSwitches += 1;
      nextSwitchAt = Date.now() + 5 * 60_000;
    }
    if (Date.now() >= nextResourceAt) {
      const sample = await processSample(manager.child?.pid);
      if (sample) resourceSamples.push(sample);
      nextResourceAt = Date.now() + 10_000;
    }
    await new Promise((resolveWait) => setTimeout(resolveWait, 2_000));
  }
} finally {
  const finalStatus = manager.currentStatus;
  await manager.stop(5_000, "stability test completed");
  globalThis.__mantisConfig = undefined;
  for (const [key, value] of previous) { if (value === undefined) delete process.env[key]; else process.env[key] = value; }
  await managerBundle.cleanup();
  await clientBundle.cleanup();
  await rm(storage, { recursive: true, force: true });
  await rm(workspaceA, { recursive: true, force: true });
  await rm(workspaceB, { recursive: true, force: true });
  const summary = {
    status: healthFailures === 0 && indexStatusFailures === 0 && chatFailures === 0 ? "passed" : "failed",
    duration_ms: Date.now() - startedAt,
    requested_duration_ms: durationMs,
    health_success: healthSuccess,
    health_failures: healthFailures,
    health_average_ms: healthLatencies.length ? healthLatencies.reduce((sum, value) => sum + value, 0) / healthLatencies.length : 0,
    health_p95_ms: percentile(healthLatencies, 0.95),
    health_max_ms: healthLatencies.length ? Math.max(...healthLatencies) : 0,
    index_status_success: indexStatusSuccess,
    index_status_failures: indexStatusFailures,
    chat_success: chatSuccess,
    chat_failures: chatFailures,
    workspace_switches: workspaceSwitches,
    restart_count: 0,
    resource_samples: resourceSamples.length,
    peak_working_set: resourceSamples.length ? Math.max(...resourceSamples.map((item) => Number(item.WorkingSet ?? 0))) : 0,
    peak_private_memory: resourceSamples.length ? Math.max(...resourceSamples.map((item) => Number(item.PrivateMemory ?? 0))) : 0,
    final_state: finalStatus.state,
  };
  await writeFile(resultPath, `${JSON.stringify(summary, null, 2)}\n`, "utf8");
  console.log(JSON.stringify(summary, null, 2));
}
