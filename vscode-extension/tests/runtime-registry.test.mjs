import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { test } from "node:test";
import { build } from "esbuild";

const extensionRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));

async function loadRegistry() {
  const result = await build({ entryPoints: [join(extensionRoot, "src", "backend", "runtimeRegistry.ts")], bundle: true, platform: "node", format: "esm", target: "node20", write: false, sourcemap: false });
  const storage = await mkdtemp(join(tmpdir(), "mantis-runtime-registry-"));
  const modulePath = join(storage, "registry.mjs");
  await import("node:fs/promises").then(({ writeFile }) => writeFile(modulePath, result.outputFiles[0].text, "utf8"));
  return { module: await import(`${pathToFileURL(modulePath).href}?${Date.now()}`), storage, cleanup: () => rm(storage, { recursive: true, force: true }) };
}

test("runtime registry serializes concurrent claims into one compatible runtime", async (t) => {
  const loaded = await loadRegistry();
  t.after(() => loaded.cleanup());
  const path = join(loaded.storage, "runtime-registry.json");
  const identity = { installationDirectory: "D:\\ai_agents", pythonPath: "D:\\ai_agents\\.venv\\Scripts\\python.exe", offlineMode: true, protocolVersion: "1" };
  const claims = await Promise.all(Array.from({ length: 8 }, () => new loaded.module.BackendRuntimeRegistry(path).claim(identity)));
  assert.equal(new Set(claims.map((claim) => claim.record.runtimeId)).size, 1);
  assert.equal(new Set(claims.map((claim) => claim.leaseId)).size, 8);
  const document = JSON.parse(await readFile(path, "utf8"));
  assert.equal(document.runtimes.length, 1);
  assert.equal(Object.keys(document.runtimes[0].leases).length, 8);
  for (const claim of claims) await new loaded.module.BackendRuntimeRegistry(path).release(claim.record.runtimeId, claim.leaseId, "test cleanup");
  await new loaded.module.BackendRuntimeRegistry(path).remove(claims[0].record.runtimeId);
  assert.deepEqual(JSON.parse(await readFile(path, "utf8")).runtimes, []);
});

test("execution engine is part of managed runtime compatibility", async (t) => {
  const loaded = await loadRegistry();
  t.after(() => loaded.cleanup());
  const path = join(loaded.storage, "runtime-registry.json");
  const legacy = { installationDirectory: "D:\\ai_agents", pythonPath: "D:\\ai_agents\\.venv\\Scripts\\python.exe", offlineMode: true, protocolVersion: "1", agentExecutionEngine: "legacy" };
  const agentLoop = { ...legacy, agentExecutionEngine: "agent_loop" };
  const first = await new loaded.module.BackendRuntimeRegistry(path).claim(legacy);
  const second = await new loaded.module.BackendRuntimeRegistry(path).claim(agentLoop);
  assert.notEqual(second.record.runtimeId, first.record.runtimeId);
  await new loaded.module.BackendRuntimeRegistry(path).release(first.record.runtimeId, first.leaseId, "test cleanup");
  await new loaded.module.BackendRuntimeRegistry(path).release(second.record.runtimeId, second.leaseId, "test cleanup");
  await new loaded.module.BackendRuntimeRegistry(path).remove(first.record.runtimeId);
  await new loaded.module.BackendRuntimeRegistry(path).remove(second.record.runtimeId);
});

test("runtime registry rejects stale process leases and stores no credentials", async (t) => {
  const loaded = await loadRegistry();
  t.after(() => loaded.cleanup());
  const path = join(loaded.storage, "runtime-registry.json");
  const stale = {
    version: 1,
    runtimes: [{
      runtimeId: "stale-runtime", ownerPid: 999999, ownerType: "vscode-extension", backendPid: 999998,
      port: 8123, url: "http://127.0.0.1:8123", installationDirectory: "D:\\old", pythonPath: "D:\\old\\python.exe",
      offlineMode: true, protocolVersion: "1", createdAt: new Date(0).toISOString(), startupAt: new Date(0).toISOString(),
      lastHeartbeat: new Date(0).toISOString(), lifecycleState: "healthy", restartCount: 0,
      leases: { stale: { leaseId: "stale", ownerPid: 999999, ownerType: "vscode-extension", acquiredAt: new Date(0).toISOString(), lastHeartbeat: new Date(0).toISOString(), expiresAt: new Date(0).toISOString() } }
    }]
  };
  const { writeFile } = await import("node:fs/promises");
  await writeFile(path, JSON.stringify(stale), "utf8");
  const claim = await new loaded.module.BackendRuntimeRegistry(path).claim({ installationDirectory: "D:\\ai_agents", pythonPath: "D:\\ai_agents\\.venv\\Scripts\\python.exe", offlineMode: true, protocolVersion: "1" });
  assert.notEqual(claim.record.runtimeId, "stale-runtime");
  const content = await readFile(path, "utf8");
  assert.equal(content.includes("ANTHROPIC_API_KEY"), false);
  await new loaded.module.BackendRuntimeRegistry(path).release(claim.record.runtimeId, claim.leaseId, "test cleanup");
});
