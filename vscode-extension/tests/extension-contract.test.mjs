import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const packageJson = JSON.parse(await readFile(new URL("../package.json", import.meta.url), "utf8"));
const extensionSource = await readFile(new URL("../src/extension.ts", import.meta.url), "utf8");
const clientSource = await readFile(new URL("../src/client/mantisClient.ts", import.meta.url), "utf8");
const sessionSource = await readFile(new URL("../src/auth/session.ts", import.meta.url), "utf8");
const managerSource = await readFile(new URL("../src/backend/backendManager.ts", import.meta.url), "utf8");

test("manifest exposes the Mantis activity bar and F5 entry point", () => {
  assert.equal(packageJson.name, "mantis");
  assert.equal(packageJson.main, "./dist/extension.js");
  assert.equal(packageJson.contributes.viewsContainers.activitybar[0].id, "mantis");
  assert.equal(packageJson.contributes.views.mantis[0].id, "mantis.assistantView");
  assert.ok(packageJson.contributes.commands.some((item) => item.command === "mantis.openChat"));
  assert.ok(packageJson.contributes.configuration.properties["mantis.backend.offlineTestMode"]);
});

test("extension uses the real session and development chat contracts", () => {
  assert.match(sessionSource, /\/api\/v1\/session/);
  assert.match(clientSource, /\/api\/v1\/development\/chat/);
  assert.match(clientSource, /X-Development-Token/);
  assert.match(clientSource, /workspace_path/);
  assert.match(extensionSource, /registerWebviewViewProvider/);
});

test("managed backend is loopback-only, owned, and offline-safe", () => {
  assert.match(managerSource, /127\.0\.0\.1/);
  assert.match(managerSource, /MANTIS_WORKER_PROVIDER = "mock"/);
  assert.match(managerSource, /ANTHROPIC_LIVE_CALLS_ENABLED = "false"/);
  assert.match(managerSource, /child\.kill\(\)/);
  assert.match(managerSource, /windowsHide: true/);
});
