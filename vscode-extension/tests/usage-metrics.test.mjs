import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import test from "node:test";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const source = (relative) => readFile(path.join(root, relative), "utf8");

test("usage dashboard renders runtime optimization and provider ledger separately", async () => {
  const app = await source("webview/src/App.tsx");
  for (const label of ["Estimated original input", "Estimated optimized input", "Net input saved (negative = added)", "Net estimated input change", "Workspace context added", "Conversation compression", "Tool-output net saved (negative = added)", "Duplicate context removed", "Truncated content", "Cache creation tokens", "Cache read tokens", "Configured spending limit", "Remaining authorized budget"]) {
    assert.ok(app.includes(label), `dashboard should show ${label}`);
  }
  assert.match(app, /Persistent provider ledger totals are historical/);
  assert.match(app, /MockProvider usage is simulated and non-billable/);
});

test("usage metrics refresh on dashboard open, request completion/failure, workspace and conversation changes, and reconnect", async () => {
  const host = await source("src/views/mantisViewProvider.ts");
  assert.match(host, /message\.type === "usage"[\s\S]*?usageRequested = true[\s\S]*?showUsage\(\)/);
  assert.match(host, /if \(message\.type === "send"\) await this\.showUsage\(\)/);
  assert.match(host, /this\.postResult\(result\);\s*await this\.showUsage\(\)/);
  assert.match(host, /status\.state === "connected" && this\.usageRequested/);
  assert.match(host, /if \(this\.usageRequested\) await this\.showUsage\(\)/);
  assert.match(host, /optimizationMetrics\(this\.workspaceId, this\.conversationId\)/);
});

test("runtime optimization endpoint is called with active workspace and session scope", async () => {
  const client = await source("src/client/mantisClient.ts");
  assert.match(client, /optimizationMetrics\(workspaceId\?: string, sessionId\?: string/);
  assert.match(client, /development\/optimization-metrics/);
  assert.match(client, /workspace_id/);
  assert.match(client, /session_id/);
});
