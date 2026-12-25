import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const packageJson = JSON.parse(await readFile(new URL("../package.json", import.meta.url), "utf8"));
const extensionSource = await readFile(new URL("../src/extension.ts", import.meta.url), "utf8");
const clientSource = await readFile(new URL("../src/client/mantisClient.ts", import.meta.url), "utf8");
const sessionSource = await readFile(new URL("../src/auth/session.ts", import.meta.url), "utf8");
const managerSource = await readFile(new URL("../src/backend/backendManager.ts", import.meta.url), "utf8");
const viewSource = await readFile(new URL("../src/views/mantisViewProvider.ts", import.meta.url), "utf8");
const terminalSource = await readFile(new URL("../src/terminal/terminalCapture.ts", import.meta.url), "utf8");
const previewSource = await readFile(new URL("../src/edit/editPreviewManager.ts", import.meta.url), "utf8");
const appSource = await readFile(new URL("../webview/src/App.tsx", import.meta.url), "utf8");
const styleSource = await readFile(new URL("../webview/src/styles.css", import.meta.url), "utf8");

test("manifest exposes the Mantis activity bar and F5 entry point", () => {
  assert.equal(packageJson.name, "mantis");
  assert.equal(packageJson.main, "./dist/extension.js");
  assert.ok(packageJson.activationEvents.includes("onStartupFinished"));
  assert.equal(packageJson.contributes.viewsContainers.activitybar[0].id, "mantis");
  assert.equal(packageJson.contributes.views.mantis[0].id, "mantis.assistantView");
  assert.ok(packageJson.contributes.commands.some((item) => item.command === "mantis.openChat"));
  assert.ok(packageJson.contributes.configuration.properties["mantis.backend.offlineTestMode"]);
  assert.equal(packageJson.contributes.configuration.properties["mantis.backend.offlineTestMode"].scope, "resource");
  assert.ok(packageJson.contributes.configuration.properties["mantis.terminalCapture.enabled"]);
});

test("shell integration is available on the declared VS Code engine", () => {
  const engine = String(packageJson.engines.vscode);
  const match = engine.match(/(?:\^|>=|~)?(\d+)\.(\d+)/);
  assert.ok(match, `Could not parse VS Code engine: ${engine}`);
  assert.ok(Number(match[1]) > 1 || Number(match[1]) === 1 && Number(match[2]) >= 93, `Shell integration requires VS Code >= 1.93: ${engine}`);
});

test("extension uses the real session and development chat contracts", () => {
  assert.match(sessionSource, /\/api\/v1\/session/);
  assert.match(clientSource, /\/api\/v1\/development\/chat/);
  assert.match(clientSource, /X-Development-Token/);
  assert.match(clientSource, /workspace_path/);
  assert.match(clientSource, /\/code-quality\/scan/);
  assert.match(viewSource, /codeQualityScan/);
  assert.match(appSource, /Exact duplicate blocks/);
  assert.match(appSource, /Similar functions/);
  assert.match(appSource, /Unused imports/);
  assert.match(extensionSource, /registerWebviewViewProvider/);
});

test("Copilot fallback is reserved for transport failures and backend errors remain visible", () => {
  assert.match(clientSource, /class BackendUnavailableError/);
  assert.match(clientSource, /class BackendResponseError/);
  assert.match(clientSource, /throw new BackendResponseError\(response\.status/);
  assert.match(viewSource, /if \(!\(backendError instanceof BackendUnavailableError\)\) throw backendError/);
  assert.doesNotMatch(viewSource, /Usage data is unavailable while the backend is disconnected/);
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
  assert.match(clientSource, /updateEditDraft/);
  assert.match(clientSource, /\/draft\/\$\{encodedPath\}/);
  assert.match(viewSource, /this\.client\.updateEditDraft/);
  assert.match(viewSource, /this\.preview\.show\(updated\.change_set_id/);
  assert.match(previewSource, /registerTextDocumentContentProvider\("mantis-edit-preview"/);
  assert.match(previewSource, /executeCommand\("vscode\.diff"/);
  assert.match(appSource, /Review before files change/);
  assert.match(appSource, /Accept All/);
  assert.match(appSource, /Reject All/);
  assert.match(appSource, /Save draft and refresh diff/);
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

test("multi-file proposals support reverting one file or every applied file", () => {
  assert.match(appSource, /send\("undo", change\.path\)/);
  assert.match(appSource, /Revert all applied files/);
  assert.match(viewSource, /decideEdit\(proposal\.task_id, "undo", proposal, paths\)/);
  assert.match(clientSource, /paths: paths \?\? \[\]/);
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

test("conversation history is listable, scoped, resumable, renameable and deletable", () => {
  assert.match(clientSource, /listConversations/);
  assert.match(clientSource, /getConversation\(conversationId: string, workspaceId\?/);
  assert.match(clientSource, /appendConversationMessage/);
  assert.match(clientSource, /renameConversation/);
  assert.match(clientSource, /deleteConversation/);
  assert.match(viewSource, /historyList/);
  assert.match(viewSource, /openConversation/);
  assert.match(viewSource, /Conversation belongs to a different workspace/);
  assert.match(viewSource, /appendConversationMessage\(this\.conversationId/);
  assert.match(appSource, /history-drawer/);
  assert.match(appSource, /Search chats/);
  assert.match(appSource, /Rename chat/);
  assert.match(appSource, /Delete chat/);
});

test("malformed proposal payloads are normalized without crashing the webview", () => {
  assert.match(appSource, /function normalizeProposal/);
  assert.match(appSource, /if \(!proposal\) \{ setError\("Mantis received an invalid edit proposal/);
  assert.match(appSource, /Array\.isArray\(proposal\.changes\)/);
  assert.match(appSource, /Array\.isArray\(change\.depends_on\)/);
});

test("Ask captures only scoped, redacted integrated-terminal output", () => {
  assert.match(extensionSource, /new TerminalCapture\(/);
  assert.match(extensionSource, /terminalCapture/);
  assert.match(terminalSource, /onDidStartTerminalShellExecution/);
  assert.match(terminalSource, /execution\.read\(\)/);
  assert.match(terminalSource, /copyLastCommandOutput/);
  assert.match(terminalSource, /env\.clipboard\.readText/);
  assert.match(terminalSource, /env\.clipboard\.writeText/);
  assert.match(terminalSource, /terminalCwd/);
  assert.match(terminalSource, /fallbackAttempts/);
  assert.match(terminalSource, /onDidEndTerminalShellExecution/);
  assert.match(terminalSource, /exitCode: event\.exitCode/);
  assert.match(terminalSource, /startEvents/);
  assert.match(terminalSource, /shellIntegrationAvailable/);
  assert.match(terminalSource, /lastFilterReason/);
  assert.match(terminalSource, /cwd=missing/);
  assert.match(terminalSource, /stripAnsi/);
  assert.match(terminalSource, /redactTerminalSecrets/);
  assert.match(terminalSource, /MAX_COMMANDS/);
  assert.match(terminalSource, /MAX_OUTPUT_CHARS/);
  assert.match(terminalSource, /getConfiguration\("mantis"\)/);
  assert.match(viewSource, /latestFor\(text, this\.workspacePath\)/);
  assert.match(viewSource, /terminal_output: terminal\?\.output/);
  assert.match(viewSource, /context_refs: terminal \? \["@terminal"\]/);
  assert.match(viewSource, /terminalAttachment/);
  assert.match(viewSource, /terminal chain:/);
  assert.match(viewSource, /payload_output/);
  assert.match(appSource, /Terminal attached:/);
  assert.match(appSource, /Mantis system message/);
  assert.match(appSource, /terminalDiagnostics/);
  assert.match(clientSource, /terminal_output\?/);
  assert.doesNotMatch(terminalSource, /writeFile|appendFile|createWriteStream/);
});
