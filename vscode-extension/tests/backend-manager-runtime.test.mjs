import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { createServer } from "node:net";
import { createServer as createHttpServer } from "node:http";
import { execFile, spawn } from "node:child_process";
import { test } from "node:test";
import { build } from "esbuild";

const extensionRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));
const repoRoot = resolve(extensionRoot, "..");
const python = join(repoRoot, ".venv", "Scripts", "python.exe");

function processExecutablePath(pid) {
  if (process.platform !== "win32") return Promise.resolve(undefined);
  return new Promise((resolvePath) => {
    execFile("powershell.exe", ["-NoLogo", "-NoProfile", "-Command", `$p=Get-Process -Id ${Number(pid)} -ErrorAction SilentlyContinue; if ($p) { $p.Path }`], { windowsHide: true, timeout: 2_000 }, (_error, stdout) => resolvePath(String(stdout ?? "").trim() || undefined));
  });
}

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

async function availablePort() {
  const server = createServer();
  await new Promise((resolveListen, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolveListen); });
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  await new Promise((resolveClose) => server.close(resolveClose));
  return port;
}

async function waitForHealth(url, timeoutMs = 30_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(`${url}/health`);
      if (response.ok) return;
    } catch { /* backend is still starting */ }
    await new Promise((resolveWait) => setTimeout(resolveWait, 250));
  }
  throw new Error("Independent backend did not become healthy.");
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
    assert.match(output.lines.join("\n"), /Health check \/health response received: HTTP 200/);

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

test("MantisClient keeps HTTP errors distinct from an unavailable backend", async (t) => {
  const clientBundle = await loadProductionModule(join(extensionRoot, "src", "client", "mantisClient.ts"));
  t.after(() => clientBundle.cleanup());
  const { MantisClient, BackendResponseError, BackendUnavailableError } = clientBundle.module;
  const output = outputCollector();
  const server = createHttpServer((request, response) => {
    response.setHeader("content-type", "application/json");
    if (request.url === "/api/v1/session") {
      response.end(JSON.stringify({ token: "test-session" }));
      return;
    }
    response.statusCode = 503;
    response.end(JSON.stringify({ detail: { code: "provider_unavailable", message: "Provider is unavailable." } }));
  });
  await new Promise((resolveListen, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolveListen); });
  t.after(() => new Promise((resolveClose) => server.close(resolveClose)));
  const address = server.address();
  assert.ok(address && typeof address === "object");
  const responseClient = new MantisClient(() => `http://127.0.0.1:${address.port}`, output);
  await assert.rejects(
    () => responseClient.chat({ task_id: "http-error", task: "inspect Git", mode: "ask" }),
    (error) => error instanceof BackendResponseError && error.status === 503 && /Provider is unavailable/.test(error.message),
  );
  const unavailableUrl = `http://127.0.0.1:${await availablePort()}`;
  const unavailableClient = new MantisClient(() => unavailableUrl, output);
  await assert.rejects(
    () => unavailableClient.chat({ task_id: "network-error", task: "inspect Git", mode: "ask" }),
    (error) => error instanceof BackendUnavailableError,
  );
});

test("MantisClient saves an edited proposal draft through the scoped Edit endpoint", async (t) => {
  const bundle = await loadProductionModule(join(extensionRoot, "src", "client", "mantisClient.ts"));
  t.after(() => bundle.cleanup());
  const { MantisClient } = bundle.module;
  let requestData;
  const server = createHttpServer(async (request, response) => {
    if (request.url === "/api/v1/session") {
      response.setHeader("content-type", "application/json");
      response.end(JSON.stringify({ token: "draft-session" }));
      return;
    }
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    requestData = { method: request.method, url: request.url, token: request.headers["x-development-token"], body: JSON.parse(Buffer.concat(chunks).toString("utf8")) };
    response.setHeader("content-type", "application/json");
    response.end(JSON.stringify({ task_id: "draft-task", changes: [] }));
  });
  await new Promise((resolveListen, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolveListen); });
  t.after(() => new Promise((resolveClose) => server.close(resolveClose)));
  const address = server.address();
  assert.ok(address && typeof address === "object");
  const client = new MantisClient(() => `http://127.0.0.1:${address.port}`, outputCollector());
  await client.updateEditDraft("draft-task", "src/my file.ts", { change_set_id: "proposal-1", task_id: "draft-task", workspace_id: "workspace-1", conversation_id: "conversation-1", instruction: "edit", summary: "draft", status: "pending", changes: [] }, "export const value = 2;\n");
  assert.equal(requestData.method, "PUT");
  assert.equal(requestData.url, "/api/v1/development/edit/draft-task/draft/src/my%20file.ts");
  assert.equal(requestData.token, "draft-session");
  assert.equal(requestData.body.proposal_id, "proposal-1");
  assert.equal(requestData.body.workspace_id, "workspace-1");
  assert.equal(requestData.body.proposed_content, "export const value = 2;\n");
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

test("existing BackendManager mode connects without owning or stopping the backend", async (t) => {
  if (!existsSync(python)) { t.skip(`Python interpreter not found: ${python}`); return; }
  const managerBundle = await loadProductionModule(join(extensionRoot, "src", "backend", "backendManager.ts"));
  const clientBundle = await loadProductionModule(join(extensionRoot, "src", "client", "mantisClient.ts"));
  t.after(async () => { await managerBundle.cleanup(); await clientBundle.cleanup(); });
  const { BackendManager } = managerBundle.module;
  const { MantisClient } = clientBundle.module;
  const storage = await mkdtemp(join(tmpdir(), "mantis-existing-runtime-"));
  const workspacePath = await mkdtemp(join(tmpdir(), "mantis-existing-workspace-"));
  t.after(() => rm(storage, { recursive: true, force: true }));
  t.after(() => rm(workspacePath, { recursive: true, force: true }));
  const port = await availablePort();
  const url = `http://127.0.0.1:${port}`;
  const child = spawn(python, ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", String(port)], { cwd: repoRoot, env: offlineEnvironment(storage), windowsHide: true, stdio: "ignore" });
  t.after(() => { if (!child.killed && child.exitCode === null) child.kill(); });
  await waitForHealth(url);
  const output = outputCollector();
  const manager = new BackendManager(contextFor(storage), output);
  const client = new MantisClient(() => manager.url, output);
  globalThis.__mantisConfig = { mode: "existing", url, startupTimeoutSeconds: 15, healthCheckIntervalSeconds: 0.1, healthRequestTimeoutMilliseconds: 1_000, automaticRestart: false, offlineTestMode: true };
  try {
    const status = await manager.ensureStarted();
    assert.equal(status.state, "waiting");
    assert.equal(status.owned, false);
    const connection = await client.connect();
    assert.equal(connection.health.provider, "mock");
    const workspace = await client.openWorkspace(workspacePath, true);
    const conversation = await client.createConversation("Existing backend smoke", workspace.workspace_id);
    const chat = await client.chat({ task_id: `existing-${Date.now()}`, task: "Confirm the existing backend is connected.", mode: "ask", workspace_id: workspace.workspace_id, conversation_id: conversation.conversation_id, model_profile: "general" });
    assert.ok(chat.answer.length > 0);
    assert.equal(chat.mode, "ask");
    await manager.stop();
    assert.equal(child.exitCode, null);
    await waitForHealth(url, 5_000);
  } finally {
    delete globalThis.__mantisConfig;
    await manager.stop();
    if (!child.killed && child.exitCode === null) child.kill();
  }
});

test("two managed clients share one compatible backend and release only their own lease", async (t) => {
  if (!existsSync(python)) { t.skip(`Python interpreter not found: ${python}`); return; }
  const managerBundle = await loadProductionModule(join(extensionRoot, "src", "backend", "backendManager.ts"));
  t.after(() => managerBundle.cleanup());
  const { BackendManager } = managerBundle.module;
  const storage = await mkdtemp(join(tmpdir(), "mantis-multi-window-runtime-"));
  t.after(() => rm(storage, { recursive: true, force: true }));
  const isolatedEnvironment = offlineEnvironment(storage);
  const previousEnvironment = new Map(Object.keys({ ...isolatedEnvironment, MANTIS_RUNTIME_REGISTRY_PATH: "" }).map((key) => [key, process.env[key]]));
  process.env.MANTIS_RUNTIME_REGISTRY_PATH = join(storage, "runtime-registry.json");
  t.after(() => { for (const [key, value] of previousEnvironment) { if (value === undefined) delete process.env[key]; else process.env[key] = value; } });
  Object.assign(process.env, isolatedEnvironment);
  globalThis.__mantisConfig = { startupTimeoutSeconds: 30, healthCheckIntervalSeconds: 0.1, healthRequestTimeoutMilliseconds: 1_000, port: 8001, offlineTestMode: true, automaticRestart: false };
  const first = new BackendManager(contextFor(storage), outputCollector());
  const second = new BackendManager(contextFor(storage), outputCollector());
  try {
    const firstStatus = await first.ensureStarted();
    const secondStatus = await second.ensureStarted();
    assert.equal(firstStatus.state, "waiting");
    assert.equal(secondStatus.state, "waiting");
    assert.equal(secondStatus.url, firstStatus.url);
    assert.equal(secondStatus.runtimeId, firstStatus.runtimeId);
    await second.stop();
    assert.equal(first.currentStatus.state, "waiting");
    await first.check();
    assert.equal(first.currentStatus.state, "waiting");
  } finally {
    await second.stop();
    await first.stop();
    delete globalThis.__mantisConfig;
  }
});

test("managed backend crash is recovered with a fresh session and workspace chat", async (t) => {
  if (!existsSync(python)) { t.skip(`Python interpreter not found: ${python}`); return; }
  const managerBundle = await loadProductionModule(join(extensionRoot, "src", "backend", "backendManager.ts"));
  const clientBundle = await loadProductionModule(join(extensionRoot, "src", "client", "mantisClient.ts"));
  t.after(async () => { await managerBundle.cleanup(); await clientBundle.cleanup(); });
  const { BackendManager } = managerBundle.module;
  const { MantisClient } = clientBundle.module;
  const storage = await mkdtemp(join(tmpdir(), "mantis-recovery-runtime-"));
  const workspacePath = await mkdtemp(join(tmpdir(), "mantis-recovery-workspace-"));
  t.after(() => rm(storage, { recursive: true, force: true }));
  t.after(() => rm(workspacePath, { recursive: true, force: true }));
  const isolatedEnvironment = offlineEnvironment(storage);
  const previousEnvironment = new Map(Object.keys({ ...isolatedEnvironment, MANTIS_RUNTIME_REGISTRY_PATH: "" }).map((key) => [key, process.env[key]]));
  Object.assign(process.env, isolatedEnvironment);
  process.env.MANTIS_RUNTIME_REGISTRY_PATH = join(storage, "runtime-registry.json");
  t.after(() => { for (const [key, value] of previousEnvironment) { if (value === undefined) delete process.env[key]; else process.env[key] = value; } });
  globalThis.__mantisConfig = { startupTimeoutSeconds: 30, healthCheckIntervalSeconds: 0.1, healthRequestTimeoutMilliseconds: 1_000, port: 8001, offlineTestMode: true, automaticRestart: true, maxAutomaticRestartAttempts: 3 };
  const output = outputCollector();
  const manager = new BackendManager(contextFor(storage), output);
  const client = new MantisClient(() => manager.url, output);
  try {
    const before = await manager.ensureStarted();
    const firstConnection = await client.connect();
    assert.equal(firstConnection.health.provider, "mock");
    const firstRuntimeId = before.runtimeId;
    const child = manager.child;
    assert.ok(child?.pid, "managed child process was not exposed to the runtime test");
    child.kill();
    const deadline = Date.now() + 30_000;
    while (Date.now() < deadline && (manager.currentStatus.state !== "waiting" || manager.currentStatus.runtimeId === firstRuntimeId)) await new Promise((resolveWait) => setTimeout(resolveWait, 250));
    assert.equal(manager.currentStatus.state, "waiting");
    assert.notEqual(manager.currentStatus.runtimeId, firstRuntimeId);
    const renewed = await client.connect();
    assert.equal(renewed.health.provider, "mock");
    const workspace = await client.openWorkspace(workspacePath, true);
    const conversation = await client.createConversation("Recovery smoke", workspace.workspace_id);
    const chat = await client.chat({ task_id: `recovery-${Date.now()}`, task: "Confirm recovery with a short response.", mode: "ask", workspace_id: workspace.workspace_id, conversation_id: conversation.conversation_id, model_profile: "general" });
    assert.ok(chat.answer.length > 0);
    assert.match(output.lines.join("\n"), /Scheduling backend restart attempt|Runtime identity validated/);
  } finally {
    delete globalThis.__mantisConfig;
    await manager.stop();
  }
});

test("twenty real managed lifecycle cycles release the port and child process", async (t) => {
  if (!existsSync(python)) { t.skip(`Python interpreter not found: ${python}`); return; }
  const managerBundle = await loadProductionModule(join(extensionRoot, "src", "backend", "backendManager.ts"));
  t.after(() => managerBundle.cleanup());
  const { BackendManager } = managerBundle.module;
  const storage = await mkdtemp(join(tmpdir(), "mantis-twenty-cycles-"));
  t.after(() => rm(storage, { recursive: true, force: true }));
  const isolatedEnvironment = offlineEnvironment(storage);
  const previousEnvironment = new Map(Object.keys({ ...isolatedEnvironment, MANTIS_RUNTIME_REGISTRY_PATH: "" }).map((key) => [key, process.env[key]]));
  Object.assign(process.env, isolatedEnvironment);
  process.env.MANTIS_RUNTIME_REGISTRY_PATH = join(storage, "runtime-registry.json");
  t.after(() => { for (const [key, value] of previousEnvironment) { if (value === undefined) delete process.env[key]; else process.env[key] = value; } });
  globalThis.__mantisConfig = { startupTimeoutSeconds: 30, healthCheckIntervalSeconds: 0.1, healthRequestTimeoutMilliseconds: 1_000, port: 8001, offlineTestMode: true, automaticRestart: false };
  const manager = new BackendManager(contextFor(storage), outputCollector());
  const stoppedPids = [];
  try {
    for (let cycle = 1; cycle <= 20; cycle += 1) {
      const status = await manager.ensureStarted();
      assert.equal(status.state, "waiting", `cycle ${cycle} did not become healthy`);
      assert.equal(status.owned, true);
      const child = manager.child;
      assert.ok(child?.pid, `cycle ${cycle} had no managed backend PID`);
      stoppedPids.push(child.pid);
      const port = Number(new URL(status.url).port);
      await manager.stop(5_000, `completed lifecycle cycle ${cycle}`);
      assert.equal(manager.currentStatus.state, "stopped");
      const portAvailable = await new Promise((resolveAvailable) => {
        const server = createServer();
        server.once("error", () => resolveAvailable(false));
        server.listen(port, "127.0.0.1", () => server.close(() => resolveAvailable(true)));
      });
      assert.equal(portAvailable, true, `cycle ${cycle} did not release port ${port}`);
    }
    for (const pid of stoppedPids) {
      // Windows may reuse a terminated PID quickly. Verify the executable
      // identity rather than treating an unrelated reused PID as an orphan.
      const executable = await processExecutablePath(pid);
      if (executable) assert.notEqual(executable.toLowerCase(), python.toLowerCase(), `owned backend PID ${pid} remained after lifecycle shutdown`);
      else { try { process.kill(pid, 0); assert.fail(`owned backend PID ${pid} remained after lifecycle shutdown`); } catch (error) { if (error?.code !== "ESRCH") throw error; } }
    }
  } finally {
    delete globalThis.__mantisConfig;
    await manager.stop();
  }
});
