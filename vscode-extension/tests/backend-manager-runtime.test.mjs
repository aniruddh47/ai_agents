import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { test } from "node:test";
import { build } from "esbuild";

const extensionRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));
const repoRoot = resolve(extensionRoot, "..");
const python = join(repoRoot, ".venv", "Scripts", "python.exe");

const vscodeMock = `
export class Disposable {
  constructor(fn = () => {}) { this.fn = fn; }
  dispose() { this.fn(); }
}
export const workspace = {
  getConfiguration: () => ({ get: (key, fallback) => globalThis.__mantisConfig?.[key] ?? fallback })
};
`;

async function loadProductionModule(entryPoint) {
  const result = await build({
    entryPoints: [entryPoint],
    bundle: true,
    platform: "node",
    format: "esm",
    target: "node20",
    write: false,
    sourcemap: false,
    plugins: [{
      name: "vscode-test-mock",
      setup(buildApi) {
        buildApi.onResolve({ filter: /^vscode$/ }, () => ({ path: "vscode-mock", namespace: "mock" }));
        buildApi.onLoad({ filter: /.*/, namespace: "mock" }, () => ({ contents: vscodeMock, loader: "js" }));
      }
    }]
  });
  const temporary = await mkdtemp(join(tmpdir(), "mantis-manager-module-"));
  const modulePath = join(temporary, "module.mjs");
  await import("node:fs/promises").then(({ writeFile }) => writeFile(modulePath, result.outputFiles[0].text, "utf8"));
  return { module: await import(`${pathToFileURL(modulePath).href}?${Date.now()}`), cleanup: () => rm(temporary, { recursive: true, force: true }) };
}

function contextFor(storagePath) {
  return {
    extensionPath: extensionRoot,
    globalStorageUri: { fsPath: storagePath }
  };
}

function outputCollector() {
  const lines = [];
  return { lines, appendLine: (line) => lines.push(line) };
}

function offlineEnvironment(storagePath) {
  return {
    ...process.env,
    ANTHROPIC_LIVE_CALLS_ENABLED: "false",
    ALLOW_PAID_MODELS: "false",
    ANTHROPIC_MAX_REQUEST_COST_USD: "0",
    ANTHROPIC_MAX_SESSION_COST_USD: "0",
    ANTHROPIC_MAX_DAILY_COST_USD: "0",
    ANTHROPIC_MAX_TOTAL_COST_USD: "0",
    ANTHROPIC_CROSS_PROVIDER_FALLBACK: "false",
    MANTIS_OFFLINE_MODE: "1",
    MANTIS_WORKER_PROVIDER: "mock",
    LOCALAPPDATA: join(storagePath, "localappdata"),
    MANTIS_RUN_DB_PATH: join(storagePath, "runs.sqlite3")
  };
}

test("production BackendManager starts, authenticates, registers, retries and cleans up", async (t) => {
  if (!existsSync(python)) { t.skip(`Python interpreter not found: ${python}`); return; }
  const managerBundle = await loadProductionModule(join(extensionRoot, "src", "backend", "backendManager.ts"));
  const clientBundle = await loadProductionModule(join(extensionRoot, "src", "client", "mantisClient.ts"));
  t.after(async () => { await managerBundle.cleanup(); await clientBundle.cleanup(); });
  const { BackendManager } = managerBundle.module;
  const { MantisClient } = clientBundle.module;
  const storage = await mkdtemp(join(tmpdir(), "mantis-manager-runtime-"));
  t.after(() => rm(storage, { recursive: true, force: true }));
  const output = outputCollector();
  const manager = new BackendManager(contextFor(storage), output);
  const client = new MantisClient(() => manager.url, output);
  const previousEnvironment = new Map(Object.keys(offlineEnvironment(storage)).map((key) => [key, process.env[key]]));
  Object.assign(process.env, offlineEnvironment(storage));
  t.after(() => { for (const [key, value] of previousEnvironment) { if (value === undefined) delete process.env[key]; else process.env[key] = value; } });
  globalThis.__mantisConfig = { startupTimeoutSeconds: 60, healthCheckIntervalSeconds: 0.5, healthRequestTimeoutMilliseconds: 3000, port: 8001, offlineTestMode: true, automaticRestart: false };
  try {
    const startedAt = Date.now();
    const status = await manager.ensureStarted();
    const elapsed = Date.now() - startedAt;
    assert.equal(status.state, "waiting");
    assert.equal(status.owned, true);
    assert.ok(elapsed < 60_000, `startup exceeded global deadline: ${elapsed}ms`);
    assert.match(output.lines.join("\n"), /Begin readiness polling/);
    assert.match(output.lines.join("\n"), /Health response received: HTTP 200/);

    const connection = await client.connect();
    assert.equal(connection.health.provider, "mock");
    const diagnostics = await client.testBackendConnectivity();
    assert.equal(diagnostics.filter((probe) => probe.status === 200).length, 5);
    assert.equal(diagnostics.some((probe) => probe.transport === "fetch" && probe.path === "/health" && probe.headers_received && probe.parsed), true);
    assert.equal(diagnostics.some((probe) => probe.transport === "node:http" && probe.path === "/api/v1/development/health" && probe.headers_received && probe.parsed), true);
    const workspacePath = await mkdtemp(join(tmpdir(), "mantis-manager-workspace-"));
    t.after(() => rm(workspacePath, { recursive: true, force: true }));
    const workspace = await client.openWorkspace(workspacePath, true);
    assert.ok(workspace.workspace_id);
    manager.setConnectionState("connected", "Connected.", connection.health.provider);
    assert.equal(manager.currentStatus.state, "connected");
    assert.match(output.lines.join("\n"), /Session authentication successful/);

    for (let cycle = 0; cycle < 3; cycle += 1) {
      await manager.stop();
      assert.equal(manager.currentStatus.state, "stopped");
      const cycleStatus = await manager.ensureStarted();
      assert.equal(cycleStatus.state, "waiting");
      assert.equal(cycleStatus.owned, true);
    }
    await manager.stop();
    assert.equal(manager.currentStatus.state, "stopped");
  } finally {
    await manager.stop();
    delete globalThis.__mantisConfig;
  }
});

test("production BackendManager fails bounded startup and can retry", async (t) => {
  if (!existsSync(python)) { t.skip(`Python interpreter not found: ${python}`); return; }
  const managerBundle = await loadProductionModule(join(extensionRoot, "src", "backend", "backendManager.ts"));
  t.after(() => managerBundle.cleanup());
  const { BackendManager } = managerBundle.module;
  const storage = await mkdtemp(join(tmpdir(), "mantis-manager-timeout-"));
  t.after(() => rm(storage, { recursive: true, force: true }));
  const output = outputCollector();
  const manager = new BackendManager(contextFor(storage), output);
  globalThis.__mantisConfig = { mode: "existing", url: "http://127.0.0.1:9", startupTimeoutSeconds: 1, healthCheckIntervalSeconds: 0.1, healthRequestTimeoutMilliseconds: 100, automaticRestart: false };
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => new Promise(() => {});
  try {
    const startedAt = Date.now();
    await assert.rejects(() => manager.ensureStarted(), /unavailable|deadline|health|timed out/i);
    assert.ok(Date.now() - startedAt < 3_000, "hanging health request exceeded the global startup deadline");
    assert.equal(manager.currentStatus.state, "failed");
    assert.match(output.lines.join("\n"), /Readiness deadline expired|timed out/);
  } finally {
    globalThis.fetch = originalFetch;
    delete globalThis.__mantisConfig;
    await manager.stop();
  }
});
