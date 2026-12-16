import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { test } from "node:test";

const extensionRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));
const repoRoot = resolve(extensionRoot, "..");
const python = join(repoRoot, ".venv", "Scripts", "python.exe");

async function freePort() {
  const server = createServer();
  await new Promise((resolveListen, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolveListen); });
  const address = server.address();
  const port = address.port;
  await new Promise((resolveClose) => server.close(resolveClose));
  return port;
}

async function waitFor(url, timeoutMs = 60_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(3_000) });
      if (response.ok) return;
    } catch { /* backend is still starting */ }
    await new Promise((resolveWait) => setTimeout(resolveWait, 500));
  }
  throw new Error(`Timed out waiting for ${url}`);
}

test("managed offline backend supports authenticated workspace and Ask flow", async (t) => {
  if (!existsSync(python)) { t.skip(`Python interpreter not found: ${python}`); return; }
  const port = await freePort();
  const storage = await mkdtemp(join(tmpdir(), "mantis-extension-runtime-"));
  const workspace = await mkdtemp(join(tmpdir(), "mantis-extension-workspace-"));
  const env = {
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
    LOCALAPPDATA: join(storage, "localappdata"),
    MANTIS_RUN_DB_PATH: join(storage, "runs.sqlite3"),
  };
  const startedAt = Date.now();
  const child = spawn(python, ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", String(port)], { cwd: repoRoot, env, windowsHide: true, stdio: "ignore" });
  try {
    const base = `http://127.0.0.1:${port}`;
    await waitFor(`${base}/health`);
    console.log(`[runtime] backend health ready in ${Date.now() - startedAt}ms`);
    const rootHealth = await (await fetch(`${base}/health`)).json();
    assert.equal(rootHealth.provider, "mock");
    const session = await (await fetch(`${base}/api/v1/session`)).json();
    const headers = { "Content-Type": "application/json", "X-Development-Token": session.token };
    const capabilitiesResponse = await fetch(`${base}/api/v1/development/capabilities`, { headers });
    assert.equal(capabilitiesResponse.status, 200);
    const workspaceResponse = await fetch(`${base}/api/v1/development/workspaces/open`, { method: "POST", headers, body: JSON.stringify({ workspace_path: workspace, trusted: true }) });
    assert.equal(workspaceResponse.status, 200);
    const opened = await workspaceResponse.json();
    const conversationResponse = await fetch(`${base}/api/v1/development/conversations`, { method: "POST", headers, body: JSON.stringify({ title: "Offline runtime smoke", workspace_id: opened.workspace_id }) });
    assert.equal(conversationResponse.status, 200);
    const conversation = await conversationResponse.json();
    const chatResponse = await fetch(`${base}/api/v1/development/chat`, { method: "POST", headers, body: JSON.stringify({ task_id: "extension-runtime-smoke", task: "Explain this workspace in one sentence.", mode: "ask", workspace_id: opened.workspace_id, conversation_id: conversation.conversation_id, model_profile: "sonnet" }) });
    assert.equal(chatResponse.status, 200);
    const chat = await chatResponse.json();
    assert.equal(chat.answer, "Mock response");
    assert.equal(chat.usage.total_tokens, 15);
  } finally {
    child.kill();
    await Promise.allSettled([rm(storage, { recursive: true, force: true }), rm(workspace, { recursive: true, force: true })]);
  }
});
