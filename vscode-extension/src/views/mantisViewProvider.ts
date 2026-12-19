import * as vscode from "vscode";
import { randomUUID } from "node:crypto";
import { AuthenticationError, MantisClient } from "../client/mantisClient";
import { BackendManager } from "../backend/backendManager";
import type { ChatResult, Conversation } from "../types";

type HostMessage =
  | { type: "ready" }
  | { type: "send"; text: string; mode: "ask" | "plan"; model: string }
  | { type: "newChat" }
  | { type: "history" }
  | { type: "usage" }
  | { type: "usageClosed" }
  | { type: "openSettings" }
  | { type: "retryConnection" }
  | { type: "showDiagnostics" }
  | { type: "selectWorkspace" }
  | { type: "backend"; action: "start" | "restart" | "stop" | "check" }
  | { type: "addSelection" };

function isHostMessage(value: unknown): value is HostMessage {
  if (!value || typeof value !== "object" || typeof (value as { type?: unknown }).type !== "string") return false;
  const message = value as Record<string, unknown>;
  if (message.type === "ready" || message.type === "newChat" || message.type === "history" || message.type === "usage" || message.type === "usageClosed" || message.type === "openSettings" || message.type === "retryConnection" || message.type === "showDiagnostics" || message.type === "selectWorkspace" || message.type === "addSelection") return true;
  if (message.type === "send") return typeof message.text === "string" && (message.mode === "ask" || message.mode === "plan") && typeof message.model === "string";
  if (message.type === "backend") return message.action === "start" || message.action === "restart" || message.action === "stop" || message.action === "check";
  return false;
}

export class MantisViewProvider implements vscode.WebviewViewProvider {
  public static readonly viewType = "mantis.assistantView";
  private view: vscode.WebviewView | undefined;
  private workspaceId: string | undefined;
  private workspacePath: string | undefined;
  private conversationId: string | undefined;
  private usageRequested = false;
  private composerContext: string | undefined;
  private connectionPromise: Promise<void> | undefined;
  private connectionGeneration = 0;
  private indexingTimer: ReturnType<typeof setInterval> | undefined;

  public constructor(
    private readonly extensionUri: vscode.Uri,
    private readonly backend: BackendManager,
    private readonly client: MantisClient,
    private readonly output: vscode.OutputChannel
  ) {
    backend.onStatus((status) => {
      if (status.state === "starting" || status.state === "connecting" || status.state === "reconnecting") {
        client.resetSession();
        // Initial startup is part of the active connection attempt. The
        // generation guard is advanced by explicit refreshes and workspace
        // changes, so an initial `starting` event cannot invalidate itself.
        if (status.state === "reconnecting") this.connectionGeneration += 1;
      }
      this.post({ type: "backend", status });
      if (status.state === "connected" && this.usageRequested) void this.showUsage();
      // A recovered backend is healthy before the webview has a fresh session.
      // Re-run the normal authenticated/workspace handshake without replaying
      // any mutating task or paid model request.
      if (status.state === "waiting" && !this.connectionPromise) {
        void this.refreshConnection().catch((error: unknown) => this.reportConnectionFailure(error));
      }
    });
  }

  public resolveWebviewView(webviewView: vscode.WebviewView): void {
    this.view = webviewView;
    webviewView.webview.options = {
      enableScripts: true,
      localResourceRoots: [vscode.Uri.joinPath(this.extensionUri, "dist", "webview"), vscode.Uri.joinPath(this.extensionUri, "media")]
    };
    webviewView.webview.html = this.html(webviewView.webview);
    webviewView.webview.onDidReceiveMessage((message: unknown) => void this.handleMessage(message));
    webviewView.onDidDispose(() => { if (this.view === webviewView) this.view = undefined; });
  }

  public reveal(): void { this.view?.show?.(true); }

  public setComposerContext(value: string): void {
    this.composerContext = value;
    this.post({ type: "composerContext", value });
    this.reveal();
  }

  public newChat(): void { this.conversationId = undefined; this.post({ type: "newChat" }); if (this.usageRequested) void this.showUsage(); }

  public async refreshConnection(): Promise<void> {
    if (this.connectionPromise) return this.connectionPromise;
    const generation = ++this.connectionGeneration;
    const deadline = Date.now() + this.backend.startupDeadlineMs();
    this.connectionPromise = this.connectAndSync(generation, deadline).finally(() => { this.connectionPromise = undefined; });
    return this.connectionPromise;
  }

  public async handleWorkspaceChange(): Promise<void> {
    if (!this.backend.isProcessReady()) return;
    await this.syncWorkspace();
    if (this.backend.currentStatus.state !== "connected") this.backend.setConnectionState("connected", this.workspaceId ? "Connected." : "Connected; no workspace selected.");
  }

  public async showDiagnostics(): Promise<void> {
    const status = this.backend.currentStatus;
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] diagnostics: ${JSON.stringify({ status, workspaceId: this.workspaceId, workspacePath: this.workspacePath })}`);
    this.output.show(true);
    try {
      const connection = await this.client.connect();
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] diagnostics: authenticated provider=${connection.health.provider}, model=${connection.health.model_id}`);
    } catch (error: unknown) {
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] diagnostics: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  /** Used only by the isolated VS Code Extension Host integration harness. */
  public async runExtensionHostSmokeTest(): Promise<Record<string, unknown>> {
    await this.refreshConnection();
    if (this.backend.currentStatus.state !== "connected") throw new Error(`Extension did not reach connected state: ${this.backend.currentStatus.message ?? this.backend.currentStatus.state}`);
    if (!this.workspaceId) throw new Error("Extension host smoke test requires a trusted workspace.");
    const conversation = await this.client.createConversation("Extension Host smoke test", this.workspaceId);
    const common = { workspace_id: this.workspaceId, conversation_id: conversation.conversation_id, model_profile: "general" } as const;
    const ask = await this.client.chat({ ...common, task_id: randomUUID(), task: "Reply with a short offline smoke-test confirmation.", mode: "ask" });
    const plan = await this.client.chat({ ...common, task_id: randomUUID(), task: "Give a two-step offline smoke-test plan.", mode: "plan" });
    const spendingBeforeRestart = await this.client.spending();
    const optimization = await this.client.optimizationMetrics(this.workspaceId, conversation.conversation_id);
    await vscode.commands.executeCommand("workbench.view.extension.mantis");
    await vscode.commands.executeCommand("mantis.openChat");
    await this.showUsage();
    await vscode.commands.executeCommand("mantis.newChat");
    await vscode.commands.executeCommand("mantis.openChat");
    await vscode.commands.executeCommand("mantis.restartBackend");
    const recovered = await this.client.connect();
    await this.refreshConnection();
    if (recovered.health.provider !== "mock" || this.backend.currentStatus.state !== "connected") {
      throw new Error("Extension Host failed to reconnect after managed backend restart.");
    }
    return {
      status: this.backend.currentStatus,
      workspace_id: this.workspaceId,
      workspace_path: this.workspacePath,
      conversation_id: conversation.conversation_id,
      ask: { answer: ask.answer, model: ask.model_used, usage: ask.usage },
      plan: { answer: plan.answer, model: plan.model_used, usage: plan.usage },
      usage_dashboard: {
        provider: spendingBeforeRestart.active_provider,
        mock_non_billable: spendingBeforeRestart.mock_usage_non_billable,
        input_tokens: spendingBeforeRestart.input_tokens,
        output_tokens: spendingBeforeRestart.output_tokens,
        request_count: optimization.metrics.model_requests,
        estimated_tokens_saved: optimization.metrics.estimated_tokens_saved,
        net_estimated_tokens_change: optimization.metrics.net_estimated_tokens_change,
        context_utilization_percentage: optimization.metrics.context_utilization_percentage,
      },
      backend_reconnect_after_restart: recovered.health.provider === "mock",
      webview_open_and_reopened: true,
    };
  }

  private async handleMessage(raw: unknown): Promise<void> {
    if (!isHostMessage(raw)) return;
    const message = raw;
    try {
      if (message.type === "ready") {
        this.output.appendLine(`[Mantis ${new Date().toISOString()}] Webview ready.`);
        this.post({ type: "backend", status: this.backend.currentStatus });
        this.postWorkspaceSnapshot();
        if (this.composerContext) this.post({ type: "composerContext", value: this.composerContext });
        await this.refreshConnection().catch((error: unknown) => this.reportConnectionFailure(error));
      } else if (message.type === "send") {
        await this.send(message);
      } else if (message.type === "newChat") {
        this.newChat();
      } else if (message.type === "usageClosed") {
        this.usageRequested = false;
      } else if (message.type === "history") {
        await this.showHistory();
      } else if (message.type === "usage") {
        this.usageRequested = true;
        await this.showUsage();
      } else if (message.type === "openSettings") {
        await vscode.commands.executeCommand("workbench.action.openSettings", "@ext:mantis-local.mantis");
      } else if (message.type === "retryConnection") {
        await this.refreshConnection().catch((error: unknown) => this.reportConnectionFailure(error));
      } else if (message.type === "showDiagnostics") {
        await this.showDiagnostics();
      } else if (message.type === "selectWorkspace") {
        await vscode.commands.executeCommand("mantis.selectWorkspace");
      } else if (message.type === "backend") {
        await this.runBackendCommand(message.action);
      } else if (message.type === "addSelection") {
        const selection = vscode.window.activeTextEditor?.document.getText(vscode.window.activeTextEditor.selection) ?? "";
        if (selection) this.setComposerContext(selection);
      }
    } catch (error: unknown) {
      this.post({ type: "busy", value: false });
      this.post({ type: "error", message: error instanceof Error ? error.message : String(error) });
      if (message.type === "send") await this.showUsage();
    }
  }

  private async send(message: Extract<HostMessage, { type: "send" }>): Promise<void> {
    const text = message.text.trim();
    if (!text) return;
    await this.refreshConnection();
    await this.syncWorkspace();
    if (!this.conversationId) {
      const conversation = await this.client.createConversation(text.slice(0, 80), this.workspaceId);
      this.conversationId = conversation.conversation_id;
    }
    const editor = vscode.window.activeTextEditor;
    const currentFile = editor ? vscode.workspace.asRelativePath(editor.document.uri, false) : undefined;
    const selection = editor && !editor.selection.isEmpty ? editor.document.getText(editor.selection) : this.composerContext;
    this.composerContext = undefined;
    this.post({ type: "user", content: text });
    this.post({ type: "busy", value: true });
    const result = await this.client.chat({
      task_id: randomUUID(),
      task: text,
      mode: message.mode,
      model_profile: message.model,
      workspace_id: this.workspaceId,
      conversation_id: this.conversationId,
      current_file: currentFile,
      current_content: editor?.document.getText(),
      selection,
      // The active editor is sent separately as current_file. ContextService
      // decides whether it is relevant to this request; treating every active
      // editor as an explicit @file reference injected unrelated files into
      // greetings and general programming questions.
    });
    this.postResult(result);
    await this.showUsage();
    this.post({ type: "busy", value: false });
  }

  private async showHistory(): Promise<void> {
    const conversations = await this.client.listConversations(this.workspaceId);
    if (!conversations.length) { vscode.window.showInformationMessage("No Mantis conversations found."); return; }
    const picked = await vscode.window.showQuickPick(conversations.map((item) => ({ label: item.title, description: item.updated_at, item })));
    if (!picked) return;
    this.conversationId = picked.item.conversation_id;
    const conversation = await this.client.getConversation(this.conversationId);
    this.post({ type: "historyLoaded", conversation });
    if (this.usageRequested) await this.showUsage();
    this.reveal();
  }

  private async showUsage(): Promise<void> {
    try {
      const [snapshot, optimization] = await Promise.all([
        this.client.spending(),
        this.client.optimizationMetrics(this.workspaceId, this.conversationId),
      ]);
      this.post({ type: "usage", snapshot });
      this.post({ type: "optimization", snapshot: optimization });
    } catch (error: unknown) {
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] usage unavailable: ${error instanceof Error ? error.message : String(error)}`);
      this.post({ type: "usageError", message: "Usage data is unavailable while the backend is disconnected." });
    }
  }

  private async runBackendCommand(action: Extract<HostMessage, { type: "backend" }>["action"]): Promise<void> {
    if (action === "start") await this.backend.ensureStarted();
    if (action === "restart") await this.backend.restart();
    if (action === "check") await this.backend.check();
    if (action === "stop") { await this.backend.stop(); this.client.resetSession(); }
    if (action !== "stop") await this.refreshConnection();
    this.post({ type: "backend", status: this.backend.currentStatus });
  }

  private async connectAndSync(generation: number, deadline: number): Promise<void> {
    await this.backend.ensureStarted();
    if (generation !== this.connectionGeneration) return;
    const remaining = deadline - Date.now();
    if (remaining <= 0) throw new Error("Mantis connection deadline expired before authentication.");
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), remaining);
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] Begin authentication.`);
    this.backend.setConnectionState("authenticating", "Authenticating the Mantis session.");
    let connection: Awaited<ReturnType<MantisClient["connect"]>>;
    try {
      connection = await this.client.connect(controller.signal);
    } catch (error: unknown) {
      clearTimeout(timer);
      this.reportConnectionFailure(error);
      throw error;
    }
    if (generation !== this.connectionGeneration) { clearTimeout(timer); return; }
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] Capabilities loaded.`);
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] Session authentication successful; provider=${connection.health.provider}.`);
    try {
      const modelMetadata = await this.client.models(controller.signal);
      this.post({ type: "models", models: modelMetadata.profiles });
    } catch (error: unknown) {
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] model metadata unavailable: ${error instanceof Error ? error.message : String(error)}`);
    }
    this.backend.setConnectionState("registering-workspace", "Registering the active VS Code workspace.", connection.health.provider);
    try {
      await this.syncWorkspace(controller.signal);
      if (generation !== this.connectionGeneration) return;
      this.backend.setConnectionState("connected", this.workspaceId ? "Connected." : "Connected; no workspace selected.", connection.health.provider);
      this.post({ type: "capabilities", capabilities: connection.capabilities });
    } finally {
      clearTimeout(timer);
    }
  }

  private async syncWorkspace(signal?: AbortSignal): Promise<void> {
    const folder = vscode.workspace.workspaceFolders?.[0];
    if (!folder) {
      this.workspaceId = undefined;
      this.workspacePath = undefined;
      this.conversationId = undefined;
      this.post({ type: "workspace", selected: false, trusted: vscode.workspace.isTrusted, message: "No workspace selected" });
      if (this.usageRequested) void this.showUsage();
      return;
    }
    if (!vscode.workspace.isTrusted) {
      this.workspaceId = undefined;
      this.workspacePath = undefined;
      this.conversationId = undefined;
      this.post({ type: "workspace", selected: false, trusted: false, path: folder.uri.fsPath, message: "Trust this VS Code workspace to register it with Mantis." });
      if (this.usageRequested) void this.showUsage();
      return;
    }
    if (this.workspaceId && this.workspacePath === folder.uri.fsPath) {
      this.postWorkspaceSnapshot();
      return;
    }
    try {
      const folderPath = folder.uri.fsPath;
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] Register workspace: ${folderPath}`);
      const workspace = await this.client.openWorkspace(folderPath, true, signal);
      if (vscode.workspace.workspaceFolders?.[0]?.uri.fsPath !== folderPath) return;
      this.workspaceId = workspace.workspace_id;
      this.workspacePath = folder.uri.fsPath;
      this.conversationId = undefined;
      this.post({ type: "workspace", selected: true, trusted: true, name: workspace.name, path: workspace.workspace_path, multiple: (vscode.workspace.workspaceFolders?.length ?? 0) > 1, indexing: workspace.indexing, filesComplete: workspace.files_complete });
      this.startIndexingStatus(workspace.workspace_id, workspace.workspace_path);
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] Workspace registration successful: ${workspace.workspace_path}`);
      if (this.usageRequested) void this.showUsage();
    } catch (error: unknown) {
      if (signal?.aborted) throw error;
      this.workspaceId = undefined;
      this.workspacePath = undefined;
      this.conversationId = undefined;
      this.post({ type: "workspace", selected: false, trusted: true, path: folder.uri.fsPath, message: error instanceof Error ? `Workspace unavailable: ${error.message}` : "Workspace registration failed." });
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] workspace registration failed: ${error instanceof Error ? error.message : String(error)}`);
      if (this.usageRequested) void this.showUsage();
    }
  }

  private postWorkspaceSnapshot(): void {
    const folder = vscode.workspace.workspaceFolders?.[0];
    this.post({
      type: "workspace",
      selected: Boolean(this.workspaceId),
      trusted: vscode.workspace.isTrusted,
      name: this.workspaceId ? undefined : folder?.name,
      path: this.workspacePath ?? folder?.uri.fsPath,
      message: this.workspaceId ? undefined : folder ? (vscode.workspace.isTrusted ? "Registering workspace…" : "Trust this workspace to connect it.") : "No workspace selected"
    });
  }

  private startIndexingStatus(workspaceId: string, workspacePath: string): void {
    if (this.indexingTimer) clearInterval(this.indexingTimer);
    const poll = async (): Promise<void> => {
      try {
        const status = await this.client.indexStatus(workspaceId);
        const jobStatus = String(status.job_status ?? "");
        this.post({ type: "workspace", selected: true, trusted: true, name: workspacePath.split(/[\\/]/).pop() ?? "Workspace", path: workspacePath, indexing: status });
        if (["completed", "partial", "failed", "cancelled"].includes(jobStatus)) {
          if (this.indexingTimer) clearInterval(this.indexingTimer);
          this.indexingTimer = undefined;
        }
      } catch (error: unknown) {
        this.output.appendLine(`[Mantis ${new Date().toISOString()}] indexing status unavailable: ${error instanceof Error ? error.message : String(error)}`);
      }
    };
    void poll();
    this.indexingTimer = setInterval(() => void poll(), 1_500);
  }

  private reportConnectionFailure(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    const state = error instanceof AuthenticationError ? "authentication-failed" : "failed";
    this.backend.setConnectionState(state, message);
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] ${state}: ${message}`);
    this.post({ type: "error", message });
  }

  private postResult(result: ChatResult): void {
    const offline = this.backend.currentStatus.offlineTestMode || this.backend.currentStatus.provider === "mock";
    this.post({
      type: "assistant",
      content: result.answer,
      model: result.model_used,
      provider: offline ? "mock" : (this.backend.currentStatus.provider ?? "configured"),
      offline,
      responseSource: offline ? "local" : "backend",
      usage: result.usage,
      latencyMs: result.latency_ms,
      contextFiles: result.context_files,
    });
  }

  private post(message: Record<string, unknown>): void { void this.view?.webview.postMessage(message); }

  private html(webview: vscode.Webview): string {
    const nonce = randomUUID().replace(/-/g, "");
    const script = webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "dist", "webview", "main.js"));
    const style = webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "dist", "webview", "main.css"));
    return `<!doctype html><html><head><meta charset="UTF-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src ${webview.cspSource} data:; style-src ${webview.cspSource}; script-src 'nonce-${nonce}'; connect-src 'none';"><link rel="stylesheet" href="${style}"><title>Mantis</title></head><body><div id="root"></div><script nonce="${nonce}" src="${script}"></script></body></html>`;
  }
}
