import * as vscode from "vscode";
import { BackendManager } from "./backend/backendManager";
import { MantisClient } from "./client/mantisClient";
import { MantisViewProvider } from "./views/mantisViewProvider";
import { TerminalCapture } from "./terminal/terminalCapture";

let activeBackend: BackendManager | undefined;
let setupPromptShown = false;

declare const __MANTIS_BUILD_ID__: string | undefined;
const buildIdentity = typeof __MANTIS_BUILD_ID__ === "undefined" ? "dev-unbundled" : __MANTIS_BUILD_ID__;

export function activate(context: vscode.ExtensionContext): void {
  const output = vscode.window.createOutputChannel("Mantis");
  output.appendLine(`[Mantis ${new Date().toISOString()}] Extension activated. build=${buildIdentity} extensionPath=${context.extensionPath}`);
  // Register shell integration before starting the backend or creating the view.
  // This preserves commands executed before the user opens the Mantis panel.
  const terminalCapture = new TerminalCapture(output, buildIdentity);
  const backend = new BackendManager(context, output);
  activeBackend = backend;
  const client = new MantisClient(() => backend.url, output);
  const provider = new MantisViewProvider(context.extensionUri, backend, client, output, terminalCapture);
  const status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
  status.command = "mantis.checkBackend";
  status.tooltip = "Mantis backend status";

  const updateStatus = (value = backend.currentStatus): void => {
    const icon = value.state === "connected" ? "$(pass-filled)" : value.state === "starting" || value.state === "connecting" || value.state === "waiting" || value.state === "authenticating" || value.state === "registering-workspace" || value.state === "reconnecting" || value.state === "recovering" || value.state === "degraded" ? "$(sync~spin)" : "$(circle-slash)";
    status.text = `${icon} Mantis: ${value.state}`;
    status.backgroundColor = value.state === "connected" ? undefined : new vscode.ThemeColor("statusBarItem.warningBackground");
    status.show();
  };
  const openBackendSettings = (): Thenable<unknown> => vscode.commands.executeCommand("workbench.action.openSettings", "@ext:mantis-local.mantis backend");

  context.subscriptions.push(
    output,
    terminalCapture,
    backend,
    provider,
    backend.onStatus(updateStatus),
    status,
    vscode.window.registerWebviewViewProvider(MantisViewProvider.viewType, provider, { webviewOptions: { retainContextWhenHidden: true } }),
    vscode.commands.registerCommand("mantis.openChat", () => provider.reveal()),
    vscode.commands.registerCommand("mantis.newChat", () => provider.newChat()),
    vscode.commands.registerCommand("mantis.checkBackend", async () => { await provider.refreshConnection().catch(() => undefined); updateStatus(); provider.reveal(); }),
    vscode.commands.registerCommand("mantis.retryConnection", async () => { await provider.refreshConnection().catch(() => undefined); updateStatus(); provider.reveal(); }),
    vscode.commands.registerCommand("mantis.startBackend", async () => { await provider.refreshConnection().catch(() => undefined); updateStatus(); }),
    vscode.commands.registerCommand("mantis.restartBackend", async () => { await backend.restart(); await provider.refreshConnection().catch(() => undefined); updateStatus(); }),
    vscode.commands.registerCommand("mantis.restartManagedBackend", async () => { await backend.restart(); await provider.refreshConnection().catch(() => undefined); updateStatus(); }),
    vscode.commands.registerCommand("mantis.stopBackend", async () => { await backend.stop(); updateStatus(); }),
    vscode.commands.registerCommand("mantis.showLogs", () => output.show(true)),
    vscode.commands.registerCommand("mantis.showDiagnostics", () => provider.showDiagnostics()),
    vscode.commands.registerCommand("mantis.configureBackend", () => openBackendSettings()),
    vscode.commands.registerCommand("mantis.testBackendConnectivity", async () => {
      output.show(true);
      output.appendLine(`[Mantis ${new Date().toISOString()}] Connectivity diagnostic started for ${backend.url}.`);
      try { await backend.ensureStarted(); } catch (error: unknown) { output.appendLine(`[Mantis ${new Date().toISOString()}] Startup unavailable: ${error instanceof Error ? error.message : String(error)}`); }
      const probes = await client.testBackendConnectivity();
      for (const probe of probes) output.appendLine(`[Mantis ${probe.started_at}] connectivity ${probe.transport} ${probe.path} status=${probe.status ?? "none"} duration=${probe.duration_ms}ms headers=${probe.headers_received} parsed=${probe.parsed}${probe.error ? ` error=${probe.error}` : ""}`);
      return probes;
    }),
    vscode.commands.registerCommand("mantis.selectWorkspace", async () => {
      const selected = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, canSelectMany: false, openLabel: "Open Mantis Workspace" });
      if (selected?.[0]) await vscode.commands.executeCommand("vscode.openFolder", selected[0], false);
    }),
    vscode.commands.registerCommand("mantis.openSettings", () => vscode.commands.executeCommand("workbench.action.openSettings", "@ext:mantis-local.mantis")),
    vscode.commands.registerCommand("mantis.addSelection", () => provider.attachSelection()),
    vscode.commands.registerCommand("mantis.editSelection", () => provider.startEditSelection()),
    vscode.commands.registerCommand("mantis.editCurrentFile", () => provider.startEditCurrentFile()),
    vscode.commands.registerCommand("mantis.generateTestsForActiveFile", () => provider.generateTestsForActiveFile()),
    vscode.commands.registerCommand("mantis.reviewPendingChanges", () => provider.reviewPendingChanges()),
    vscode.commands.registerCommand("mantis.acceptAllChanges", () => provider.acceptAllChanges()),
    vscode.commands.registerCommand("mantis.rejectAllChanges", () => provider.rejectAllChanges()),
    vscode.commands.registerCommand("mantis.undoLastEdit", () => provider.undoLastEdit()),
    ...(process.env.MANTIS_EXTENSION_TEST_MODE === "1" ? [
      vscode.commands.registerCommand("mantis.__testExtensionHostSmoke", () => provider.runExtensionHostSmokeTest())
    ] : []),
    vscode.workspace.onDidChangeWorkspaceFolders(() => void provider.handleWorkspaceChange()),
    vscode.workspace.onDidGrantWorkspaceTrust(() => void provider.handleWorkspaceChange())
  );
  updateStatus();
  void backend.ensureStarted().catch(async (error: unknown) => {
    const message = error instanceof Error ? error.message : String(error);
    output.appendLine(`[startup] ${message}`);
    if (!setupPromptShown && backend.currentStatus.state === "configuration-required") {
      setupPromptShown = true;
      const choice = await vscode.window.showErrorMessage("Mantis needs a trusted backend installation directory before it can start.", "Open Mantis Settings");
      if (choice) await openBackendSettings();
    }
  });
}

export async function deactivate(): Promise<void> {
  // Explicitly await cleanup so an owned Uvicorn process is not orphaned when
  // the Extension Host reloads or shuts down.
  await activeBackend?.stop();
  activeBackend = undefined;
}
