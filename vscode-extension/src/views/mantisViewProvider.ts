import * as vscode from "vscode";
import { randomUUID } from "node:crypto";
import { AuthenticationError, MantisClient } from "../client/mantisClient";
import { BackendManager } from "../backend/backendManager";
import type { ChangeSet, ChatResult, Conversation } from "../types";

type HostMessage =
  | { type: "ready" }
  | { type: "send"; text: string; mode: "ask" | "plan" | "edit"; model: string }
  | { type: "newChat" }
  | { type: "history" }
  | { type: "openSettings" }
  | { type: "retryConnection" }
  | { type: "showDiagnostics" }
  | { type: "backend"; action: "start" | "restart" | "stop" | "check" }
  | { type: "addSelection" }
  | { type: "workspace"; action: "refresh" | "openFile" | "explorer" | "scm" | "terminal" | "search"; path?: string }
  | { type: "editDecision"; taskId: string; decision: "apply" | "reject"; paths: string[] }
  | { type: "github"; action: "load" | "connect" | "issues" | "pulls" | "createIssue" | "createPull"; repository?: string; title?: string; body?: string; head?: string; base?: string };

function isHostMessage(value: unknown): value is HostMessage {
  if (!value || typeof value !== "object" || typeof (value as { type?: unknown }).type !== "string") return false;
  const message = value as Record<string, unknown>;
  if (message.type === "ready" || message.type === "newChat" || message.type === "history" || message.type === "openSettings" || message.type === "retryConnection" || message.type === "showDiagnostics" || message.type === "addSelection") return true;
  if (message.type === "send") return typeof message.text === "string" && (message.mode === "ask" || message.mode === "plan" || message.mode === "edit") && typeof message.model === "string";
  if (message.type === "backend") return message.action === "start" || message.action === "restart" || message.action === "stop" || message.action === "check";
  if (message.type === "workspace") return ["refresh", "openFile", "explorer", "scm", "terminal", "search"].includes(String(message.action)) && (message.path === undefined || typeof message.path === "string");
  if (message.type === "editDecision") return typeof message.taskId === "string" && (message.decision === "apply" || message.decision === "reject") && Array.isArray(message.paths) && message.paths.every((path) => typeof path === "string");
  if (message.type === "github") return ["load", "connect", "issues", "pulls", "createIssue", "createPull"].includes(String(message.action)) && ["repository", "title", "body", "head", "base"].every((key) => message[key] === undefined || typeof message[key] === "string");
  return false;
}

export class MantisViewProvider implements vscode.WebviewViewProvider {
  public static readonly viewType = "mantis.assistantView";
  private view: vscode.WebviewView | undefined;
  private workspaceId: string | undefined;
  private workspacePath: string | undefined;
  private conversationId: string | undefined;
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

  public newChat(): void { this.conversationId = undefined; this.post({ type: "newChat" }); }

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
      } else if (message.type === "history") {
        await this.showHistory();
      } else if (message.type === "openSettings") {
        await vscode.commands.executeCommand("workbench.action.openSettings", "@ext:mantis-local.mantis");
      } else if (message.type === "retryConnection") {
        await this.refreshConnection().catch((error: unknown) => this.reportConnectionFailure(error));
      } else if (message.type === "showDiagnostics") {
        await this.showDiagnostics();
      } else if (message.type === "backend") {
        await this.runBackendCommand(message.action);
      } else if (message.type === "addSelection") {
        const selection = vscode.window.activeTextEditor?.document.getText(vscode.window.activeTextEditor.selection) ?? "";
        if (selection) this.setComposerContext(selection);
      } else if (message.type === "workspace") {
        await this.handleWorkspaceMessage(message);
      } else if (message.type === "editDecision") {
        await this.decideEdit(message.taskId, message.decision, message.paths);
      } else if (message.type === "github") {
        await this.handleGitHubMessage(message);
      }
    } catch (error: unknown) {
      this.post({ type: "busy", value: false });
      this.post({ type: "error", message: error instanceof Error ? error.message : String(error) });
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
    if (message.mode === "edit") {
      if (!this.workspaceId) throw new Error("Open and trust a workspace before requesting an edit.");
      const proposal = await this.client.proposeEdit({
        task_id: randomUUID(),
        workspace_id: this.workspaceId,
        task: text,
        model_profile: message.model,
        current_file: currentFile,
        current_content: editor?.document.getText(),
        selection,
        context_refs: currentFile ? [`@file:${currentFile}`] : [],
      });
      const originalContentByPath: Record<string, string> = {};
      await Promise.all(proposal.changes.map(async (change) => {
        if (change.change_type === "create") { originalContentByPath[change.path] = ""; return; }
        try { originalContentByPath[change.path] = (await this.client.readFile(this.workspaceId!, change.path)).content; }
        catch { originalContentByPath[change.path] = ""; }
      }));
      this.post({ type: "editProposal", proposal, originalContentByPath });
      this.post({ type: "assistant", content: proposal.summary || "Review the proposed file changes below before applying them.", model: proposal.changes[0]?.change_type ?? "Edit proposal" });
      this.post({ type: "busy", value: false });
      return;
    }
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
      context_refs: currentFile ? [`@file:${currentFile}`] : [],
    });
    this.postResult(result);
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
    this.reveal();
  }

  private async handleWorkspaceMessage(message: Extract<HostMessage, { type: "workspace" }>): Promise<void> {
    await this.refreshConnection();
    if (message.action === "refresh") {
      await this.syncWorkspace();
      if (!this.workspaceId) throw new Error("Open and trust a workspace to use Mantis workspace tools.");
      const files = await this.client.listFiles(this.workspaceId);
      const status = await this.client.indexStatus(this.workspaceId);
      this.post({ type: "workspaceData", files, indexing: status, path: this.workspacePath });
    } else if (message.action === "openFile") {
      const folder = vscode.workspace.workspaceFolders?.[0];
      if (!folder || !message.path) return;
      const path = message.path.replace(/\\/g, "/");
      const parts = path.split("/").filter(Boolean);
      if (!parts.length || path.startsWith("/") || parts.some((part) => part === "." || part === "..")) throw new Error("Refusing to open a path outside the active workspace.");
      const uri = vscode.Uri.joinPath(folder.uri, ...parts);
      await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(uri), { preview: false });
    } else {
      const command = { explorer: "workbench.view.explorer", scm: "workbench.view.scm", terminal: "workbench.action.terminal.focus", search: "workbench.action.findInFiles" }[message.action];
      await vscode.commands.executeCommand(command);
    }
  }

  private async decideEdit(taskId: string, decision: "apply" | "reject", paths: string[]): Promise<void> {
    const result = decision === "apply"
      ? await this.client.applyEdit(taskId, paths, vscode.workspace.textDocuments.filter((document) => document.isDirty && vscode.workspace.getWorkspaceFolder(document.uri)).map((document) => vscode.workspace.asRelativePath(document.uri, false).replace(/\\/g, "/")))
      : await this.client.rejectEdit(taskId, paths);
    if (decision === "apply") await this.refreshOpenDocuments(result);
    this.post({ type: "editProposal", proposal: result });
  }

  private async refreshOpenDocuments(changeSet: ChangeSet): Promise<void> {
    const folder = vscode.workspace.workspaceFolders?.[0];
    if (!folder) return;
    for (const change of changeSet.changes.filter((item) => item.status === "applied")) {
      const uri = vscode.Uri.joinPath(folder.uri, ...change.path.replace(/\\/g, "/").split("/").filter(Boolean));
      const document = vscode.workspace.textDocuments.find((item) => item.uri.toString() === uri.toString());
      if (!document || document.isDirty) continue;
      const content = Buffer.from(await vscode.workspace.fs.readFile(uri)).toString("utf8");
      const edit = new vscode.WorkspaceEdit();
      edit.replace(uri, new vscode.Range(document.positionAt(0), document.positionAt(document.getText().length)), content);
      if (await vscode.workspace.applyEdit(edit)) await document.save();
    }
  }

  private async handleGitHubMessage(message: Extract<HostMessage, { type: "github" }>): Promise<void> {
    await this.refreshConnection();
    if (message.action === "connect") {
      const url = `${this.backend.url.replace(/\/$/, "")}/api/v1/github/oauth/authorize`;
      await vscode.env.openExternal(vscode.Uri.parse(url));
      this.post({ type: "githubNotice", message: "Complete GitHub authorization in your browser, then refresh this tab." });
      return;
    }
    if (message.action === "load") {
      const account = await this.client.githubAccount();
      const repositories = account.connected ? await this.client.githubRepositories() : [];
      this.post({ type: "githubData", account, repositories });
    } else if (message.repository && message.action === "issues") {
      this.post({ type: "githubItems", kind: "issues", items: await this.client.githubIssues(message.repository) });
    } else if (message.repository && message.action === "pulls") {
      this.post({ type: "githubItems", kind: "pulls", items: await this.client.githubPulls(message.repository) });
    } else if (message.repository && message.title && message.action === "createIssue") {
      const item = await this.client.githubCreateIssue(message.repository, message.title, message.body ?? "");
      this.post({ type: "githubNotice", message: `Issue #${item.number} created.` });
      this.post({ type: "githubItems", kind: "issues", items: await this.client.githubIssues(message.repository) });
    } else if (message.repository && message.title && message.head && message.base && message.action === "createPull") {
      const item = await this.client.githubCreatePull(message.repository, message.title, message.body ?? "", message.head, message.base);
      this.post({ type: "githubNotice", message: `Pull request #${item.number} created.` });
      this.post({ type: "githubItems", kind: "pulls", items: await this.client.githubPulls(message.repository) });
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
      return;
    }
    if (!vscode.workspace.isTrusted) {
      this.workspaceId = undefined;
      this.workspacePath = undefined;
      this.conversationId = undefined;
      this.post({ type: "workspace", selected: false, trusted: false, path: folder.uri.fsPath, message: "Trust this VS Code workspace to register it with Mantis." });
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
    } catch (error: unknown) {
      if (signal?.aborted) throw error;
      this.workspaceId = undefined;
      this.workspacePath = undefined;
      this.conversationId = undefined;
      this.post({ type: "workspace", selected: false, trusted: true, path: folder.uri.fsPath, message: error instanceof Error ? `Workspace unavailable: ${error.message}` : "Workspace registration failed." });
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] workspace registration failed: ${error instanceof Error ? error.message : String(error)}`);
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
    this.post({ type: "assistant", content: result.answer, model: result.model_used, usage: result.usage, latencyMs: result.latency_ms, contextFiles: result.context_files });
  }

  private post(message: Record<string, unknown>): void { void this.view?.webview.postMessage(message); }

  private html(webview: vscode.Webview): string {
    const nonce = randomUUID().replace(/-/g, "");
    const script = webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "dist", "webview", "main.js"));
    const style = webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "dist", "webview", "main.css"));
    return `<!doctype html><html><head><meta charset="UTF-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src ${webview.cspSource} data:; style-src ${webview.cspSource}; script-src 'nonce-${nonce}'; connect-src 'none';"><link rel="stylesheet" href="${style}"><title>Mantis</title></head><body><div id="root"></div><script nonce="${nonce}" src="${script}"></script></body></html>`;
  }
}
