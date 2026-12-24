import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const packageJson = JSON.parse(await readFile(new URL("../package.json", import.meta.url), "utf8"));
const extensionSource = await readFile(new URL("../src/extension.ts", import.meta.url), "utf8");
const clientSource = await readFile(new URL("../src/client/mantisClient.ts", import.meta.url), "utf8");
const sessionSource = await readFile(new URL("../src/auth/session.ts", import.meta.url), "utf8");
const managerSource = await readFile(new URL("../src/backend/backendManager.ts", import.meta.url), "utf8");
const viewSource = await readFile(new URL("../src/views/mantisViewProvider.ts", import.meta.url), "utf8");
const previewSource = await readFile(new URL("../src/edit/editPreviewManager.ts", import.meta.url), "utf8");
const appSource = await readFile(new URL("../webview/src/App.tsx", import.meta.url), "utf8");
const styleSource = await readFile(new URL("../webview/src/styles.css", import.meta.url), "utf8");

test("manifest exposes the Mantis activity bar and F5 entry point", () => {
  assert.equal(packageJson.name, "mantis");
  assert.equal(packageJson.main, "./dist/extension.js");
  assert.equal(packageJson.contributes.viewsContainers.activitybar[0].id, "mantis");
  assert.equal(packageJson.contributes.views.mantis[0].id, "mantis.assistantView");
  assert.ok(packageJson.contributes.commands.some((item) => item.command === "mantis.openChat"));
  assert.ok(packageJson.contributes.configuration.properties["mantis.backend.offlineTestMode"]);
  assert.equal(packageJson.contributes.configuration.properties["mantis.backend.offlineTestMode"].scope, "resource");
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

test("Edit Mode is wired through authenticated proposals and native read-only diffs", () => {
  for (const command of ["mantis.editSelection", "mantis.editCurrentFile", "mantis.reviewPendingChanges", "mantis.acceptAllChanges", "mantis.rejectAllChanges", "mantis.undoLastEdit"]) {
    assert.ok(packageJson.contributes.commands.some((item) => item.command === command), `${command} is contributed`);
  }
  assert.match(clientSource, /\/api\/v1\/development\/edit\/propose/);
  assert.match(clientSource, /proposal_id: proposal\.change_set_id/);
  assert.match(clientSource, /getEditPreview/);
  assert.match(viewSource, /vscode\.workspace\.isTrusted/);
  assert.match(viewSource, /document\.version !== captured\.version/);
  assert.match(viewSource, /preview\.closeProposal/);
  assert.match(viewSource, /getEditPreview/);
  assert.match(previewSource, /registerTextDocumentContentProvider\("mantis-edit-preview"/);
  assert.match(previewSource, /executeCommand\("vscode\.diff"/);
  assert.match(appSource, /Review before files change/);
  assert.match(appSource, /Accept All/);
  assert.match(appSource, /Reject All/);
  assert.match(appSource, /insertAt = index \+ 1/);
  assert.match(appSource, /No files were modified\./);
});

test("proposal cards have one heading, actionable dependencies, and a compact applied summary", () => {
  assert.match(appSource, /content: "", proposal/);
  assert.match(appSource, /<strong className="proposal-heading">\{heading\}<\/strong>/);
  assert.match(appSource, /Accept \$\{names\} before accepting \$\{item\.path\}/);
  assert.match(appSource, /Original files restored\./);
  assert.match(appSource, /Accept All/);
  assert.match(appSource, /Reject All/);
  assert.match(appSource, /aria-label=\{`Accept \$\{change\.path\}`\}/);
  assert.match(appSource, /proposal-dependencies/);
});

test("pending Mantis diffs close on decision without closing historical or unrelated diffs", () => {
  assert.match(previewSource, /closeWhenResolved = false/);
  assert.match(previewSource, /pendingPreviewUris/);
  assert.match(previewSource, /tracked\.has\(uri\.toString\(\)\)/);
  assert.match(viewSource, /change\.status === "pending"\);/);
});

test("sidebar layout keeps chat scrollable and composer visible from 280 to 700 pixels", () => {
  assert.match(appSource, /ref=\{chatRef\} className="chat"/);
  assert.match(appSource, /followLatest\.current = element\.scrollHeight - element\.scrollTop - element\.clientHeight < 64/);
  assert.match(styleSource, /height: 100dvh/);
  assert.match(styleSource, /@media \(max-width: 360px\)/);
  assert.match(styleSource, /@media \(min-width: 361px\) and \(max-width: 700px\)/);
  assert.match(styleSource, /\.composer-wrap \{ flex: 0 0 auto; \}/);
});

test("offline simulation remains visibly labeled and accessible", () => {
  assert.match(appSource, /MockProvider · simulated/);
  assert.match(appSource, /Offline simulation\. Responses use MockProvider and are not billable/);
  assert.match(appSource, /Simulated \$\{tokens\(message\.usage\?\.total_tokens\)\} tokens/);
});

test("offline mode is workspace-scoped and ignores a global test setting", () => {
  assert.match(managerSource, /workspaceFolderValue/);
  assert.match(managerSource, /global setting/);
});

test("sending during the connection handshake is not silently disabled", () => {
  assert.match(appSource, /const canAttemptSend = \["initializing", "starting", "waiting", "connecting", "authenticating", "registering-workspace", "connected", "degraded", "recovering", "reconnecting"\]/);
  assert.match(appSource, /if \(!text \|\| busy \|\| !canAttemptSend\) return/);
  assert.match(appSource, /disabled=\{\(!input\.trim\(\) && !busy\) \|\| !canAttemptSend\}/);
  const userPost = viewSource.indexOf('this.post({ type: "user", content: text });');
  const refresh = viewSource.indexOf("await this.refreshConnection();", userPost);
  assert.ok(userPost >= 0 && refresh > userPost, "the request is rendered before connection preflight");
});

test("live responses cannot be shown as a real provider when their model is mock", () => {
  assert.match(viewSource, /const isMockResult = resultProvider === "mock"/);
  assert.match(viewSource, /Live provider returned a mock response; request was rejected/);
  assert.match(viewSource, /provider: isMockResult \? "mock"/);
});

test("degraded health exposes the failing endpoint and reason in the UI", () => {
  assert.match(managerSource, /Backend \/health check failed/);
  assert.match(managerSource, /Reason: \$\{this\.lastHealthFailure/);
  assert.match(managerSource, /Health check \/health failed/);
  assert.match(appSource, /className="backend-notice" role="status"/);
  assert.match(appSource, /backend\.message \?\? "Waiting for the backend/);
});

test("provider and response language contracts are wired through Ask", () => {
  assert.match(viewSource, /result\.provider/);
  assert.match(viewSource, /model_used/);
  assert.match(appSource, /Live provider:/);
});

test("the VS Code composer does not pretend to capture the integrated terminal", () => {
  assert.doesNotMatch(viewSource, /terminal_output\s*:/);
  assert.doesNotMatch(clientSource, /terminal_output\?/);
});
