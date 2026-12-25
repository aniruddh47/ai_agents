import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import test from "node:test";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const source = (relative) => readFile(path.join(root, relative), "utf8");

test("usage dashboard renders a compact provider quota view", async () => {
  const app = await source("webview/src/App.tsx");
  for (const label of ["API limits", "Claude remaining limits", "Groq remaining limits", "Requests remaining", "No limit headers captured yet", "Dollar balance is not exposed"]) {
    assert.ok(app.includes(label), `dashboard should show ${label}`);
  }
  assert.doesNotMatch(app, /Token optimization/);
  assert.doesNotMatch(app, /Daily history/);
});

test("usage metrics refresh on dashboard open, request completion/failure, workspace and conversation changes, and reconnect", async () => {
  const host = await source("src/views/mantisViewProvider.ts");
  assert.match(host, /message\.type === "usage"[\s\S]*?usageRequested = true[\s\S]*?showUsage\(\)/);
  assert.match(host, /if \(message\.type === "send"\) await this\.showUsage\(\)/);
  assert.match(host, /this\.postResult\(result\);\s*await this\.showUsage\(\)/);
  assert.match(host, /status\.state === "connected" && this\.usageRequested/);
  assert.match(host, /if \(this\.usageRequested\) await this\.showUsage\(\)/);
  assert.doesNotMatch(host, /this\.client\.optimizationMetrics\(this\.workspaceId, this\.conversationId\)/);
});

test("backend runtime replacement re-registers the workspace and clears recovered usage errors", async () => {
  const host = await source("src/views/mantisViewProvider.ts");
  const app = await source("webview/src/App.tsx");
  assert.match(host, /connection\.health\.runtime_instance_id/);
  assert.match(host, /Backend runtime changed[\s\S]*?this\.workspaceId = undefined/);
  assert.match(host, /await this\.syncWorkspace\(controller\.signal\)/);
  assert.match(app, /case "usage": setUsageSnapshot[\s\S]*?Usage data is unavailable right now\./);
});

test("runtime optimization endpoint is called with active workspace and session scope", async () => {
  const client = await source("src/client/mantisClient.ts");
  assert.match(client, /optimizationMetrics\(workspaceId\?: string, sessionId\?: string/);
  assert.match(client, /development\/optimization-metrics/);
  assert.match(client, /workspace_id/);
  assert.match(client, /session_id/);
});
