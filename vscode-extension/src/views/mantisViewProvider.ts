import * as vscode from "vscode";
import { randomUUID } from "node:crypto";
import { AuthenticationError, MantisClient, type EditProposal } from "../client/mantisClient";
import { BackendManager } from "../backend/backendManager";
import { EditPreviewManager } from "../edit/editPreviewManager";
import type { AgentPlan, ChatResult, CommandRecord, Conversation, ExecutionRecord } from "../types";
import { TerminalCapture } from "../terminal/terminalCapture";

type HostMessage =
  | { type: "ready" }
  | { type: "send"; text: string; mode: "auto" | "ask" | "plan" | "edit" | "agent"; model: string }
  | { type: "editAction"; action: "preview" | "accept" | "reject" | "acceptAll" | "rejectAll" | "cancel" | "undo"; taskId: string; proposalId: string; path?: string }
  | { type: "planAction"; action: "approve" | "reject" | "cancel" | "modify"; planId: string; instruction?: string }
  | { type: "executionAction"; action: "start" | "pause" | "resume" | "cancel" | "retry"; executionId?: string; planId?: string; stepId?: string }
  | { type: "executionAnswer"; executionId: string; answer: string }
  | { type: "commandAction"; action: "approve" | "reject" | "cancel" | "retry"; commandId: string; payloadHash: string; confirmHighRisk?: boolean }
  | { type: "testAction"; action: "continue" | "run"; workflowId: string }
  | { type: "newChat" }
  | { type: "history" }
  | { type: "openConversation"; conversationId: string }
  | { type: "renameConversation"; conversationId: string; title: string }
  | { type: "deleteConversation"; conversationId: string }
  | { type: "usage" }
  | { type: "usageClosed" }
  | { type: "openSettings" }
  | { type: "retryConnection" }
  | { type: "showDiagnostics" }
  | { type: "selectWorkspace" }
  | { type: "backend"; action: "start" | "restart" | "stop" | "check" }
  | { type: "cancelRequest" }
  | { type: "addSelection" }
  | { type: "removeAttachment" }
  | { type: "excludeContext"; contextId: string }
  | { type: "webviewError"; message: string }
  | { type: "startEdit"; text: string; path: string; selection?: string; startLine?: number; endLine?: number; version: number; language: string; content: string };

function testReportSummary(value: unknown): string {
  const report = value && typeof value === "object" && "report" in value
    ? (value as { report?: unknown }).report
    : value;
  if (!report || typeof report !== "object") return `Test report: ${String(report ?? "unavailable")}.`;
  const data = report as Record<string, unknown>;
  const status = String(data.status ?? "completed").replaceAll("_", " ");
  const passed = Number(data.passed_tests);
  const failed = Number(data.failed_tests);
  const total = Number(data.tests_executed);
  if (Number.isFinite(passed) && Number.isFinite(failed) && Number.isFinite(total)) {
    const files = Number(data.test_files_executed);
    const fileText = Number.isFinite(files) ? ` across ${files} file${files === 1 ? "" : "s"}` : "";
    return `Test report: ${status}; ${passed}/${total} tests passed, ${failed} failed${fileText}.`;
  }
  const path = typeof data.path === "string" ? ` (${data.path})` : "";
  const exitCode = data.exit_code === undefined ? "" : `; exit code ${String(data.exit_code)}`;
  return `Test report: ${status}${path}${exitCode}.`;
}

function isHostMessage(value: unknown): value is HostMessage {
  if (!value || typeof value !== "object" || typeof (value as { type?: unknown }).type !== "string") return false;
  const message = value as Record<string, unknown>;
  if (message.type === "ready" || message.type === "newChat" || message.type === "history" || message.type === "usage" || message.type === "usageClosed" || message.type === "openSettings" || message.type === "retryConnection" || message.type === "showDiagnostics" || message.type === "selectWorkspace" || message.type === "addSelection" || message.type === "removeAttachment") return true;
  if (message.type === "excludeContext") return typeof message.contextId === "string" && message.contextId.length <= 500;
  if (message.type === "openConversation" || message.type === "deleteConversation") return typeof message.conversationId === "string";
  if (message.type === "renameConversation") return typeof message.conversationId === "string" && typeof message.title === "string";
  if (message.type === "send") return typeof message.text === "string" && ["auto", "ask", "plan", "edit", "agent"].includes(String(message.mode)) && typeof message.model === "string";
  if (message.type === "editAction") return ["preview", "accept", "reject", "acceptAll", "rejectAll", "cancel", "undo"].includes(String(message.action)) && typeof message.taskId === "string" && typeof message.proposalId === "string";
  if (message.type === "planAction") return ["approve", "reject", "cancel", "modify"].includes(String(message.action)) && typeof message.planId === "string" && (message.instruction === undefined || typeof message.instruction === "string");
  if (message.type === "executionAction") return ["start", "pause", "resume", "cancel", "retry"].includes(String(message.action)) && (message.executionId === undefined || typeof message.executionId === "string") && (message.planId === undefined || typeof message.planId === "string") && (message.stepId === undefined || typeof message.stepId === "string");
  if (message.type === "executionAnswer") return typeof message.executionId === "string" && typeof message.answer === "string" && message.answer.trim().length > 0 && message.answer.length <= 10_000;
  if (message.type === "commandAction") return ["approve", "reject", "cancel", "retry"].includes(String(message.action)) && typeof message.commandId === "string" && typeof message.payloadHash === "string" && (message.confirmHighRisk === undefined || typeof message.confirmHighRisk === "boolean");
  if (message.type === "testAction") return ["continue", "run"].includes(String(message.action)) && typeof message.workflowId === "string";
  if (message.type === "startEdit") return typeof message.text === "string" && typeof message.path === "string" && typeof message.content === "string" && typeof message.version === "number" && typeof message.language === "string";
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
  private activeRequestController: AbortController | undefined;
  private composerContext: string | undefined;
  private connectionPromise: Promise<void> | undefined;
  private connectionGeneration = 0;
  private indexingTimer: ReturnType<typeof setInterval> | undefined;
  private readonly preview: EditPreviewManager;
  private readonly proposals = new Map<string, EditProposal>();
  private readonly plans = new Map<string, AgentPlan>();
  private readonly executions = new Map<string, ExecutionRecord>();
  private readonly testingWorkflows = new Map<string, string>();
  private readonly runningTestWorkflows = new Set<string>();
  private readonly executionTimers = new Map<string, ReturnType<typeof setInterval>>();
  private readonly capturedVersions = new Map<string, { path: string; version: number; content: string; workspacePath: string; workspaceId: string }>();
  private capturedEditContext: { path: string; selection?: string; startLine?: number; endLine?: number; version: number; language: string; content: string } | undefined;
  private selectionSuppressed = false;
  private readonly excludedContextIds = new Set<string>();

  public constructor(
    private readonly extensionUri: vscode.Uri,
    private readonly backend: BackendManager,
    private readonly client: MantisClient,
    private readonly output: vscode.OutputChannel,
    private readonly terminalCapture: TerminalCapture,
  ) {
    this.preview = new EditPreviewManager();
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

  /** Attach the active editor selection without copying its source into the prompt. */
  public attachSelection(): void {
    const editor = vscode.window.activeTextEditor;
    if (!editor || editor.selection.isEmpty) {
      void vscode.window.showInformationMessage("Select code before attaching it to Mantis.");
      return;
    }
    const path = vscode.workspace.asRelativePath(editor.document.uri, false);
    const selection = editor.document.getText(editor.selection);
    const startLine = editor.selection.start.line;
    const endLine = editor.selection.end.line;
    this.composerContext = undefined;
    this.selectionSuppressed = false;
    this.capturedEditContext = {
      path, selection, startLine, endLine,
      version: editor.document.version,
      language: editor.document.languageId,
      content: editor.document.getText(),
    };
    this.post({ type: "composerContext", value: "", attachment: { path, selection, startLine, endLine, version: editor.document.version, language: editor.document.languageId } });
    this.reveal();
  }

  public newChat(): void {
    this.conversationId = undefined;
    this.excludedContextIds.clear();
    this.composerContext = undefined;
    this.capturedEditContext = undefined;
    this.selectionSuppressed = false;
    this.post({ type: "newChat" });
    this.post({ type: "proposalsCleared" });
    if (this.usageRequested) void this.showUsage();
  }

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
    const terminalDiagnostics = this.terminalCapture.diagnostics(this.workspacePath);
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] diagnostics: ${JSON.stringify({ status, workspaceId: this.workspaceId, workspacePath: this.workspacePath, terminal: terminalDiagnostics })}`);
    this.post({ type: "terminalDiagnostics", diagnostics: terminalDiagnostics });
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
        for (const proposal of this.proposals.values()) this.post({ type: "proposal", proposal });
        for (const plan of this.plans.values()) this.post({ type: "plan", plan });
        for (const execution of this.executions.values()) this.post({ type: "execution", execution });
        if (this.composerContext) this.post({ type: "composerContext", value: this.composerContext });
        await this.refreshConnection().catch((error: unknown) => this.reportConnectionFailure(error));
        await this.restoreProposalCards();
        await this.restorePlans();
        await this.restoreTestWorkflows();
      } else if (message.type === "send") {
        await this.send(message);
      } else if (message.type === "editAction") {
        await this.editAction(message);
      } else if (message.type === "planAction") {
        await this.planAction(message);
      } else if (message.type === "executionAction") {
        await this.executionAction(message);
      } else if (message.type === "executionAnswer") {
        await this.executionAnswer(message);
      } else if (message.type === "commandAction") {
        await this.commandAction(message);
      } else if (message.type === "testAction") {
        await this.testAction(message);
      } else if (message.type === "startEdit") {
        this.capturedEditContext = { path: message.path, selection: message.selection, startLine: message.startLine, endLine: message.endLine, version: message.version, language: message.language, content: message.content };
        this.post({ type: "composerContext", value: message.text, mode: "edit", attachment: { path: message.path, selection: message.selection, startLine: message.startLine, endLine: message.endLine, version: message.version, language: message.language } });
        this.reveal();
      } else if (message.type === "newChat") {
        this.newChat();
      } else if (message.type === "excludeContext") {
        this.excludedContextIds.add(message.contextId);
        this.post({ type: "contextExcluded", contextId: message.contextId });
      } else if (message.type === "usageClosed") {
        this.usageRequested = false;
      } else if (message.type === "history") {
        await this.showHistory();
      } else if (message.type === "openConversation") {
        await this.openConversation(message.conversationId);
      } else if (message.type === "renameConversation") {
        await this.renameConversation(message.conversationId, message.title);
      } else if (message.type === "deleteConversation") {
        await this.deleteConversation(message.conversationId);
      } else if (message.type === "usage") {
        this.usageRequested = true;
        await this.showUsage();
      } else if (message.type === "openSettings") {
        await vscode.commands.executeCommand("workbench.action.openSettings", "@ext:mantis-local.mantis");
      } else if (message.type === "retryConnection") {
        await this.refreshConnection().catch((error: unknown) => this.reportConnectionFailure(error));
      } else if (message.type === "cancelRequest") {
        await this.cancelActiveWork();
      } else if (message.type === "showDiagnostics") {
        await this.showDiagnostics();
      } else if (message.type === "selectWorkspace") {
        await vscode.commands.executeCommand("mantis.selectWorkspace");
      } else if (message.type === "backend") {
        await this.runBackendCommand(message.action);
      } else if (message.type === "addSelection") {
        this.attachSelection();
      } else if (message.type === "removeAttachment") {
        this.composerContext = undefined; this.capturedEditContext = undefined; this.selectionSuppressed = true; this.post({ type: "attachmentRemoved" });
      } else if (message.type === "webviewError") {
        this.output.appendLine(`[Mantis ${new Date().toISOString()}] webview render error: ${message.message}`);
      }
    } catch (error: unknown) {
      const detail = error instanceof Error ? error.message : String(error);
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] request ${message.type} failed: ${detail}`);
      const cancelled = (error instanceof DOMException && error.name === "AbortError")
        || (error instanceof Error && /cancelled|aborted/i.test(error.message))
        || (message.type === "send" && this.activeRequestController === undefined);
      this.post({ type: "busy", value: false });
      if (!cancelled) {
        this.post({ type: "progress", message: "Request failed" });
        this.post({ type: "error", message: detail });
      }
      if (message.type === "editAction") {
        const proposal = this.proposals.get(message.taskId);
        if (proposal) {
          try {
            const refreshed = await this.client.getEditProposal(proposal.task_id, proposal.workspace_id);
            this.proposals.set(proposal.task_id, refreshed);
            this.post({ type: "proposal", proposal: refreshed });
            if (refreshed.status === "conflict") await this.preview.closeProposal(refreshed.change_set_id);
          } catch { /* Preserve the original actionable decision error. */ }
        }
      }
      if (message.type === "send") this.activeRequestController = undefined;
      if (message.type === "planAction") {
        const plan = this.plans.get(message.planId);
        if (plan) this.post({ type: "plan", plan });
      }
      if (message.type === "executionAction" && message.executionId) {
        const execution = this.executions.get(message.executionId);
        if (execution) this.post({ type: "execution", execution });
      }
      if (message.type === "send") await this.showUsage();
    }
  }

  public startEditSelection(): void {
    const editor = vscode.window.activeTextEditor;
    if (!editor) { void vscode.window.showInformationMessage("Open a file before editing with Mantis."); return; }
    const selection = editor.selection.isEmpty ? undefined : editor.document.getText(editor.selection);
    const range = editor.selection;
    this.capturedEditContext = { path: vscode.workspace.asRelativePath(editor.document.uri, false), selection, startLine: selection ? range.start.line : undefined, endLine: selection ? range.end.line : undefined, version: editor.document.version, language: editor.document.languageId, content: editor.document.getText() };
    this.selectionSuppressed = false;
    this.post({ type: "composerContext", value: selection ? "Edit the selected code" : "Edit the current file", mode: "edit", attachment: { path: this.capturedEditContext.path, selection, startLine: this.capturedEditContext.startLine, endLine: this.capturedEditContext.endLine, version: this.capturedEditContext.version, language: this.capturedEditContext.language } });
    this.reveal();
  }

  public startEditCurrentFile(): void {
    const editor = vscode.window.activeTextEditor;
    if (!editor) { void vscode.window.showInformationMessage("Open a file before editing with Mantis."); return; }
    this.selectionSuppressed = false;
    this.capturedEditContext = { path: vscode.workspace.asRelativePath(editor.document.uri, false), version: editor.document.version, language: editor.document.languageId, content: editor.document.getText() };
    this.post({ type: "composerContext", value: "Edit the current file", mode: "edit", attachment: { path: this.capturedEditContext.path, version: this.capturedEditContext.version, language: this.capturedEditContext.language } });
    this.reveal();
  }

  public async reviewPendingChanges(): Promise<void> {
    this.reveal();
    let count = 0;
    for (const proposal of this.proposals.values()) {
      if (proposal.changes.some((change) => change.status === "pending")) { this.post({ type: "proposal", proposal }); count += 1; }
    }
    await this.restoreProposalCards();
    if (!count && ![...this.proposals.values()].some((proposal) => proposal.changes.some((change) => change.status === "pending"))) vscode.window.showInformationMessage("There are no pending Mantis changes.");
  }
  public async acceptAllChanges(): Promise<void> { const proposal = [...this.proposals.values()].reverse().find((item) => item.status === "pending"); if (proposal) await this.editAction({ type: "editAction", action: "acceptAll", taskId: proposal.task_id, proposalId: proposal.change_set_id }); else this.reviewPendingChanges(); }
  public async rejectAllChanges(): Promise<void> { const proposal = [...this.proposals.values()].reverse().find((item) => item.status === "pending"); if (proposal) await this.editAction({ type: "editAction", action: "rejectAll", taskId: proposal.task_id, proposalId: proposal.change_set_id }); else this.reviewPendingChanges(); }
  public async undoLastEdit(): Promise<void> { await this.restoreProposalCards(); const proposal = [...this.proposals.values()].reverse().find((item) => item.changes.some((change) => change.status === "applied")); if (proposal) await this.editAction({ type: "editAction", action: "undo", taskId: proposal.task_id, proposalId: proposal.change_set_id }); else vscode.window.showInformationMessage("There is no Mantis edit to undo."); }

  /** Propose tests for an already-written file, without modifying it. */
  public async generateTestsForActiveFile(): Promise<void> {
    if (!this.workspaceId || !this.workspacePath || !vscode.workspace.isTrusted) {
      throw new Error("Trust and register a workspace before generating tests.");
    }
    const editor = vscode.window.activeTextEditor;
    if (!editor) throw new Error("Open the source file that needs tests first.");
    const path = vscode.workspace.asRelativePath(editor.document.uri, false).replace(/\\/g, "/");
    if (!path || path.startsWith("../")) throw new Error("The active file is outside the registered workspace.");
    await this.proposeTests([path]);
  }

  public dispose(): void { this.preview.dispose(); if (this.indexingTimer) clearInterval(this.indexingTimer); for (const timer of this.executionTimers.values()) clearInterval(timer); this.executionTimers.clear(); }

  private async send(message: Extract<HostMessage, { type: "send" }>): Promise<void> {
    const text = message.text.trim();
    if (!text) return;
    // Render the request before connection/workspace preflight. If the
    // handshake fails, the request and actionable error remain visible.
    this.post({ type: "user", content: text });
    this.post({ type: "busy", value: true });
    this.post({ type: "progress", message: "Request received" });
    await this.refreshConnection();
    this.post({ type: "progress", message: "Connected; preparing workspace context" });
    await this.syncWorkspace();
    this.activeRequestController?.abort();
    const controller = new AbortController();
    this.activeRequestController = controller;
    await this.syncWorkspace(controller.signal);
    if (!this.conversationId) {
      const conversation = await this.client.createConversation(text.slice(0, 80), this.workspaceId, controller.signal);
      this.conversationId = conversation.conversation_id;
      this.post({ type: "activeConversation", conversationId: this.conversationId });
      this.post({ type: "activeConversation", conversationId: conversation.conversation_id });
    }
    // Persist the user turn before routing or model work. A timeout, provider
    // error, or failed tool request must not make the user's prompt vanish
    // from chat history.
    await this.client.appendConversationMessage(this.conversationId, { role: "user", content: text }, controller.signal);
    const editor = vscode.window.activeTextEditor;
    const captured = this.capturedEditContext;
    const currentFile = captured?.path ?? (editor ? vscode.workspace.asRelativePath(editor.document.uri, false) : undefined);
    const selection = this.selectionSuppressed ? undefined : (captured?.selection ?? (editor && !editor.selection.isEmpty ? editor.document.getText(editor.selection) : this.composerContext));
    const terminal = await this.terminalCapture.latestFor(text, this.workspacePath);
    const terminalDiagnostics = this.terminalCapture.diagnostics(this.workspacePath);
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] terminal chain: start=${terminalDiagnostics.startEvents} end=${terminalDiagnostics.endEvents} shellIntegration=${terminalDiagnostics.shellIntegrationAvailable} cwd=${terminalDiagnostics.lastCwd ?? "none"} workspace=${terminalDiagnostics.currentWorkspace ?? "none"} matched=${Boolean(terminal)} payload_output=${Boolean(terminal?.output)} payload_ref=${Boolean(terminal)}`);
    this.post({ type: "terminalDiagnostics", diagnostics: { ...terminalDiagnostics, payload_output: Boolean(terminal?.output), payload_ref: Boolean(terminal), payload_command: Boolean(terminal?.command) } });
    this.composerContext = undefined;
    let effectiveMode = message.mode;
    if (message.mode === "auto") {
      const decision = await this.client.classifyIntent({
        task: text,
        workspace_id: this.workspaceId,
        conversation_id: this.conversationId,
        model_profile: message.model,
      });
      effectiveMode = decision.task_kind === "planning" || decision.intent === "multi_step_task"
        ? "agent"
        : decision.intent === "small_edit"
          ? "edit"
          : "ask";
      this.post({ type: "routing", requestedMode: "auto", selectedMode: effectiveMode, intent: decision.intent, taskKind: decision.task_kind, confidence: decision.confidence });
      this.post({ type: "progress", message: `Routed to ${effectiveMode === "agent" ? "Agent planning" : effectiveMode === "edit" ? "approval-based Edit" : "Ask"}` });
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] routing: requested_mode=${message.mode} selected_mode=${effectiveMode} intent=${decision.intent} task_kind=${decision.task_kind}`);
    }
    this.output.appendLine(`[Mantis ${new Date().toISOString()}] terminal payload: requested_mode=${message.mode} effective_mode=${effectiveMode} output=${Boolean(terminal?.output)} command=${Boolean(terminal?.command)} exit_code=${terminal?.exitCode ?? "none"} refs=${terminal ? "@terminal" : "none"}`);
    if (effectiveMode === "edit" && (!this.workspaceId || !vscode.workspace.isTrusted)) throw new Error("Trust and register a workspace before using Edit Mode.");
    this.composerContext = undefined;
    if (effectiveMode === "agent") {
      this.post({ type: "progress", message: "Building a reviewable implementation plan" });
      if (this.workspaceId && !vscode.workspace.isTrusted) throw new Error("Trust the workspace before creating an Agent plan.");
      const plan = await this.client.createPlan({
        task_id: randomUUID(), request: text, model_profile: message.model, workspace_id: this.workspaceId,
        conversation_id: this.conversationId, current_file: currentFile, current_content: captured?.content ?? editor?.document.getText(),
        selection,
        context_refs: [
          ...(selection ? ["@selection"] : []),
          ...(terminal ? ["@terminal"] : []),
        ],
        terminal_output: terminal?.output,
        terminal_command: terminal?.command,
        terminal_exit_code: terminal?.exitCode,
      });
      this.plans.set(plan.plan_id, plan);
      this.post({ type: "plan", plan });
      this.post({ type: "progress", message: "Plan ready; waiting for your approval" });
      if (this.conversationId) {
        await this.client.appendConversationMessage(this.conversationId, {
          role: "assistant",
          content: `Agent plan created: ${plan.objective}\n${plan.steps.map((step) => `${step.order}. ${step.title}`).join("\n")}`,
        }, controller.signal);
      }
      this.clearComposerAttachment();
      await this.showUsage();
      this.post({ type: "busy", value: false });
      if (this.activeRequestController === controller) this.activeRequestController = undefined;
      return;
    }
    if (effectiveMode === "edit") {
      this.post({ type: "progress", message: "Generating an approval-gated change proposal" });
      const proposal = await this.client.proposeEdit({
        task_id: randomUUID(), task: text, model_profile: message.model, workspace_id: this.workspaceId!, conversation_id: this.conversationId,
        current_file: currentFile, current_content: captured?.content ?? editor?.document.getText(), selection,
        selection_start_line: captured?.startLine ?? (editor && selection ? editor.selection.start.line : undefined),
        selection_end_line: captured?.endLine ?? (editor && selection ? editor.selection.end.line : undefined),
        document_version: captured?.version ?? editor?.document.version, language_id: captured?.language ?? editor?.document.languageId,
        allow_broader_changes: Boolean(selection && /\b(outside the selection|whole file|entire file|other files as needed|broader changes)\b/i.test(text)),
      });
      this.proposals.set(proposal.task_id, proposal);
      if (captured && currentFile && this.workspacePath) this.capturedVersions.set(proposal.task_id, { path: currentFile, version: captured.version, content: captured.content, workspacePath: this.workspacePath, workspaceId: proposal.workspace_id });
      else if (editor && currentFile && this.workspacePath) this.capturedVersions.set(proposal.task_id, { path: currentFile, version: editor.document.version, content: editor.document.getText(), workspacePath: this.workspacePath, workspaceId: proposal.workspace_id });
      this.post({ type: "proposal", proposal });
      this.post({ type: "progress", message: "Proposal ready; waiting for file approval" });
      this.clearComposerAttachment();
      await this.showUsage();
      this.post({ type: "busy", value: false });
      if (this.activeRequestController === controller) this.activeRequestController = undefined;
      return;
    }
    const result = await this.client.chat({
      task_id: randomUUID(),
      task: text,
      mode: effectiveMode === "plan" ? "plan" : "ask",
      model_profile: message.model,
      workspace_id: this.workspaceId,
      conversation_id: this.conversationId,
      current_file: currentFile,
      current_content: captured?.content ?? editor?.document.getText(),
      selection,
      context_refs: terminal ? ["@terminal"] : undefined,
      terminal_output: terminal?.output,
      terminal_command: terminal?.command,
      terminal_exit_code: terminal?.exitCode,
      excluded_context_ids: [...this.excludedContextIds],
      // The active editor is sent separately as current_file. ContextService
      // decides whether it is relevant to this request; treating every active
      // editor as an explicit @file reference injected unrelated files into
      // greetings and general programming questions.
    }, controller.signal);
    this.post({ type: "progress", message: "Response received" });
    this.postResult(result);
    await this.showUsage();
    const workflow = String(result.metadata?.workflow ?? "");
    // Normal Ask/chat exchanges are persisted by the extension until the
    // backend chat route owns persistence. Workflow responses are persisted
    // by their approval-gated Edit/Plan/Agent endpoints to avoid duplicate turns.
    if (!workflow && this.conversationId) {
      await this.client.appendConversationMessage(this.conversationId, {
        role: "assistant",
        content: result.answer,
        model: result.model_used,
        usage: result.usage,
        latency_ms: result.latency_ms,
      }, controller.signal);
    }
    if (workflow === "propose_edit" && this.workspaceId) {
      const proposal = await this.client.proposeEdit({
        task_id: randomUUID(), task: text, model_profile: message.model, workspace_id: this.workspaceId, conversation_id: this.conversationId,
        current_file: currentFile, current_content: captured?.content ?? editor?.document.getText(), selection,
        selection_start_line: captured?.startLine ?? (editor && selection ? editor.selection.start.line : undefined),
        selection_end_line: captured?.endLine ?? (editor && selection ? editor.selection.end.line : undefined),
        document_version: captured?.version ?? editor?.document.version, language_id: captured?.language ?? editor?.document.languageId,
        allow_broader_changes: Boolean(selection && /\b(outside the selection|whole file|entire file|other files as needed|broader changes)\b/i.test(text)),
      }, controller.signal);
      this.proposals.set(proposal.task_id, proposal);
      this.post({ type: "proposal", proposal });
    } else if (workflow === "generate_tests" && this.workspaceId) {
      const paths = Array.isArray(result.metadata?.changed_paths) ? result.metadata.changed_paths.filter((item): item is string => typeof item === "string") : [];
      await this.proposeTests(paths, text);
    } else if (workflow === "tests_ran") {
      const testResult = result.metadata?.test_result;
      if (testResult) this.post({ type: "assistant", content: testReportSummary(testResult), model: "Mantis test workflow", provider: "Mantis", offline: false, responseSource: "backend" });
    }
    await this.showUsage();
    this.clearComposerAttachment();
    this.post({ type: "busy", value: false });
    if (this.activeRequestController === controller) this.activeRequestController = undefined;
  }

  private clearComposerAttachment(): void {
    this.composerContext = undefined;
    this.capturedEditContext = undefined;
    this.selectionSuppressed = false;
    this.post({ type: "attachmentRemoved" });
  }

  private async planAction(message: Extract<HostMessage, { type: "planAction" }>): Promise<void> {
    const plan = this.plans.get(message.planId);
    if (!plan) throw new Error("This Agent plan is no longer available in this conversation.");
    const updated = message.action === "modify"
      ? await this.client.modifyPlan(plan, { operation: "modify", instruction: message.instruction?.trim() ?? "" })
      : await this.client.decidePlan(plan, message.action);
    this.plans.set(updated.plan_id, updated);
    this.post({ type: "plan", plan: updated });
    await this.showUsage();
  }

  private async executionAction(message: Extract<HostMessage, { type: "executionAction" }>): Promise<void> {
    if (message.action === "start") {
      const plan = message.planId ? this.plans.get(message.planId) : undefined;
      if (!plan) throw new Error("The approved Agent plan is no longer available.");
      const approveOnce = vscode.workspace.getConfiguration("mantis.agent").get<boolean>("approveOnceForTask", false);
      const execution = await this.client.executePlan(plan, approveOnce);
      this.executions.set(execution.execution_id, execution);
      this.post({ type: "execution", execution });
      this.postExecutionActivity(execution);
      this.watchExecution(execution.execution_id);
      return;
    }
    if (!message.executionId || !this.workspaceId) throw new Error("The execution is no longer available in this workspace.");
    const execution = message.action === "retry"
      ? await this.client.retryExecution(message.executionId, this.workspaceId, this.conversationId, message.stepId)
      : await this.client.controlExecution(message.executionId, message.action, this.workspaceId, this.conversationId);
    this.executions.set(execution.execution_id, execution);
    this.post({ type: "execution", execution });
    this.postExecutionActivity(execution);
    if (["READY", "RUNNING", "WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER", "PAUSED"].includes(execution.status)) this.watchExecution(execution.execution_id);
  }

  private async executionAnswer(message: Extract<HostMessage, { type: "executionAnswer" }>): Promise<void> {
    if (!this.workspaceId) throw new Error("Register a trusted workspace before answering an Agent execution.");
    const execution = await this.client.answerExecution(message.executionId, message.answer.trim(), this.workspaceId, this.conversationId);
    this.executions.set(execution.execution_id, execution);
    this.post({ type: "execution", execution });
    this.postExecutionActivity(execution);
    this.watchExecution(execution.execution_id);
  }

  private async commandAction(message: Extract<HostMessage, { type: "commandAction" }>): Promise<void> {
    if (!this.workspaceId) throw new Error("Register a trusted workspace before approving a command.");
    const command = [...this.executions.values()].flatMap((execution) => execution.commands ?? []).find((item) => item.command_id === message.commandId);
    if (!command) throw new Error("This command request is no longer available.");
    const updated = await this.client.commandDecision(message.commandId, message.action, { workspace_id: this.workspaceId, conversation_id: this.conversationId, payload_hash: message.payloadHash, confirm_high_risk: message.confirmHighRisk ?? false });
    const execution = this.executions.get(updated.execution_id);
    if (execution) {
      this.executions.set(execution.execution_id, { ...execution, commands: (execution.commands ?? []).map((item) => item.command_id === updated.command_id ? updated : item) });
      this.post({ type: "execution", execution: this.executions.get(execution.execution_id) });
      if (["RUNNING", "READY", "WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER", "PAUSED"].includes(execution.status)) this.watchExecution(execution.execution_id);
    }
  }

  private watchExecution(executionId: string): void {
    if (this.executionTimers.has(executionId) || !this.workspaceId) return;
    const timer = setInterval(() => {
      if (!this.workspaceId) return;
      void this.client.getExecution(executionId, this.workspaceId, this.conversationId).then((execution) => {
        this.executions.set(execution.execution_id, execution);
        this.post({ type: "execution", execution });
        this.postExecutionActivity(execution);
        if (!["PENDING", "READY", "RUNNING", "WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER", "PAUSED"].includes(execution.status)) {
          const active = this.executionTimers.get(executionId);
          if (active) clearInterval(active);
          this.executionTimers.delete(executionId);
        }
        const proposalId = execution.steps.find((step) => step.proposal_id)?.proposal_id;
        if (proposalId) void this.restoreProposalCards();
      }).catch((error: unknown) => this.output.appendLine(`[Mantis ${new Date().toISOString()}] execution status unavailable: ${error instanceof Error ? error.message : String(error)}`));
    }, 1_000);
    this.executionTimers.set(executionId, timer);
  }

  private postExecutionActivity(execution: ExecutionRecord): void {
    const active = ["PENDING", "READY", "RUNNING", "WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER", "PAUSED"].includes(execution.status);
    const stepIndex = Math.max(0, execution.steps.findIndex((step) => step.step_id === execution.current_step_id));
    const current = execution.steps[stepIndex];
    const waiting = execution.status === "WAITING_FOR_APPROVAL" ? "Waiting for your approval"
      : execution.status === "WAITING_FOR_USER" ? "Waiting for your answer"
        : execution.status === "WAITING_FOR_PROVIDER" ? "Waiting for provider retry"
          : execution.status === "PAUSED" ? "Execution paused" : undefined;
    this.post({ type: "activity", activity: { active, status: execution.status, executionId: execution.execution_id, stepTitle: current?.title ?? "Preparing execution", stepNumber: execution.steps.length ? stepIndex + 1 : 0, totalSteps: execution.steps.length, startedAt: execution.started_at ?? null, waiting } });
  }

  private async editAction(message: Extract<HostMessage, { type: "editAction" }>): Promise<void> {
    const proposal = this.proposals.get(message.taskId);
    if (!proposal || proposal.change_set_id !== message.proposalId) throw new Error("This edit proposal is no longer available in this conversation.");
    const change = message.path ? proposal.changes.find((item) => item.path === message.path) : undefined;
    if (message.action === "preview") {
      if (!change) throw new Error("Proposed file was not found.");
      const normalized = change.path.replace(/\\/g, "/");
      if (change.validation_errors.length || normalized.startsWith("/") || normalized.split("/").some((part) => !part || part === "." || part === "..")) throw new Error("This proposed path failed validation and cannot be previewed.");
      const content = await this.client.getEditPreview(proposal.task_id, change.path, proposal);
      await this.preview.show(proposal.change_set_id, change.path, content.original_content, content.proposed_content, content.operation === "create", change.status === "pending");
      return;
    }
    const paths = change ? [change.path] : undefined;
    if (message.action === "accept" || message.action === "acceptAll") {
      const affected = paths ?? proposal.changes.filter((item) => item.status === "pending").map((item) => item.path);
      if (!this.workspacePath || this.workspaceId !== proposal.workspace_id) throw new Error("The active workspace changed; reopen the proposal in its original workspace.");
      const captured = this.capturedVersions.get(proposal.task_id);
      if (captured && affected.includes(captured.path)) {
        const document = vscode.workspace.textDocuments.find((item) => item.uri.fsPath === vscode.Uri.joinPath(vscode.Uri.file(captured.workspacePath), captured.path).fsPath);
        if (document && (document.version !== captured.version || document.getText() !== captured.content)) throw new Error("The document changed after proposal review. Reopen or regenerate the proposal before applying.");
      }
      const affectedSet = new Set(affected.map((path) => path.replace(/\\/g, "/")));
      const unsaved = vscode.workspace.textDocuments.filter((document) => document.isDirty && affectedSet.has(vscode.workspace.asRelativePath(document.uri, false).replace(/\\/g, "/"))).map((document) => vscode.workspace.asRelativePath(document.uri, false));
      const result = await this.client.decideEdit(proposal.task_id, "apply", proposal, affected, unsaved) as EditProposal;
      this.proposals.set(proposal.task_id, result); this.post({ type: "proposal", proposal: result });
      await this.preview.closeProposal(proposal.change_set_id);
      const testingWorkflow = this.testingWorkflows.get(proposal.task_id);
      if (testingWorkflow) {
        const allApplied = result.changes.every((item) => item.status === "applied");
        if (allApplied) {
          this.post({ type: "assistant", content: "Generated test files were applied. Approve the separate Run tests action when you are ready.", model: "Mantis test workflow", provider: "Mantis", offline: false, responseSource: "backend" });
          this.post({ type: "testWorkflow", workflow: { workflow_id: testingWorkflow, status: "awaiting_test_approval" } });
        }
    } else if (this.workspaceId) await this.proposeTests(affected, proposal.instruction);
    } else if (message.action === "reject" || message.action === "rejectAll" || message.action === "cancel") {
      const action = message.action === "cancel" ? "cancel" : "reject";
      const result = await this.client.decideEdit(proposal.task_id, action, proposal, paths) as EditProposal;
      this.proposals.set(proposal.task_id, result); this.post({ type: "proposal", proposal: result });
      await this.preview.closeProposal(proposal.change_set_id);
    } else if (message.action === "undo") {
      await this.client.decideEdit(proposal.task_id, "undo", proposal);
      const changes = proposal.changes.map((item) => item.status === "applied" ? { ...item, status: "undone" } : item);
      const updated = { ...proposal, status: changes.some((item) => item.status === "pending") ? "pending" : "undone", changes };
      this.proposals.set(proposal.task_id, updated); this.post({ type: "proposal", proposal: updated });
      await this.preview.closeProposal(proposal.change_set_id);
    }
    await this.showUsage();
  }

  private async proposeTests(changedPaths: string[], requirement?: string): Promise<void> {
    if (!this.workspaceId || !changedPaths.length) return;
    try {
      const testPlan = await this.client.proposeAutonomousTests(this.workspaceId, {
        changed_paths: changedPaths,
        model_profile: "auto",
        conversation_id: this.conversationId,
        requirement,
      });
      if (testPlan.proposal) {
        // Generated tests are restricted by the backend to new test files.
        if (testPlan.workflow_id) {
          this.testingWorkflows.set(testPlan.proposal.task_id, testPlan.workflow_id);
        }
        this.proposals.set(testPlan.proposal.task_id, testPlan.proposal);
        const count = testPlan.proposal.changes.length;
        this.post({ type: "assistant", content: `Generated ${count} test file${count === 1 ? "" : "s"}; awaiting explicit approval before applying or running them.`, model: "Mantis test workflow", provider: "Mantis", offline: false, responseSource: "backend" });
        this.post({ type: "proposal", proposal: testPlan.proposal });
        if (testPlan.workflow_id) this.post({ type: "testWorkflow", workflow: { workflow_id: testPlan.workflow_id, status: "awaiting_file_approval" } });
      } else if (testPlan.message) {
        this.post({ type: "assistant", content: testPlan.message, model: "Mantis test workflow", provider: "Mantis", offline: false, responseSource: "backend" });
        if (testPlan.workflow_id) this.post({ type: "testWorkflow", workflow: testPlan });
      }
    } catch (error: unknown) {
      const detail = error instanceof Error ? error.message : String(error);
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] autonomous test proposal unavailable: ${detail}`);
      this.post({ type: "assistant", content: `Test generation could not start: ${detail}`, model: "Mantis test workflow", provider: "Mantis", offline: false, responseSource: "backend" });
    }
  }

  private async testAction(message: Extract<HostMessage, { type: "testAction" }>): Promise<void> {
    this.post({ type: "busy", value: true });
    this.post({ type: "progress", message: message.action === "run" ? "Running approved generated tests" : "Waiting test generation is continuing" });
    if (message.action === "run") this.runningTestWorkflows.add(message.workflowId);
    try {
      if (message.action === "continue") {
        const result = await this.client.continueAutonomousTests(message.workflowId);
        if (result.proposal && typeof result.proposal === "object") {
          const proposal = result.proposal as EditProposal;
          this.proposals.set(proposal.task_id, proposal);
          this.testingWorkflows.set(proposal.task_id, message.workflowId);
          this.post({ type: "proposal", proposal });
          this.post({ type: "testWorkflow", workflow: { ...result, status: "awaiting_file_approval" } });
        } else {
          this.post({ type: "testWorkflow", workflow: result });
          if (result.message) this.post({ type: "assistant", content: String(result.message), model: "Mantis test workflow", provider: "Mantis", offline: false, responseSource: "backend" });
        }
        return;
      }
      const report = await this.runGeneratedTests(message.workflowId);
      this.post({ type: "testWorkflow", workflow: report });
      this.post({ type: "assistant", content: testReportSummary(report), model: "Mantis test workflow", provider: "Mantis", offline: false, responseSource: "backend" });
      if (["failed", "retry_limit_reached"].includes(String(report.status ?? "").toLowerCase())) {
        const correction = await this.client.proposeAutonomousCorrection(message.workflowId, { model_profile: "auto" });
        if (correction.proposal) {
          this.proposals.set(correction.proposal.task_id, correction.proposal);
          this.testingWorkflows.set(correction.proposal.task_id, message.workflowId);
          this.post({ type: "proposal", proposal: correction.proposal });
        } else if (correction.message) {
          this.post({ type: "assistant", content: correction.message, model: "Mantis test workflow", provider: "Mantis", offline: false, responseSource: "backend" });
        }
      }
    } finally {
      this.runningTestWorkflows.delete(message.workflowId);
      this.post({ type: "busy", value: false });
    }
  }

  private async cancelActiveWork(): Promise<void> {
    this.post({ type: "progress", message: "Stopping active work" });
    this.activeRequestController?.abort();
    this.activeRequestController = undefined;
    const executions = [...this.executions.values()].filter((execution) => ["PENDING", "READY", "RUNNING", "WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER", "PAUSED"].includes(execution.status));
    await Promise.all(executions.map(async (execution) => {
      if (!this.workspaceId) return;
      try {
        const updated = await this.client.controlExecution(execution.execution_id, "cancel", this.workspaceId, this.conversationId);
        this.executions.set(updated.execution_id, updated);
        this.post({ type: "execution", execution: updated });
        this.postExecutionActivity(updated);
      } catch (error: unknown) {
        this.output.appendLine(`[Mantis ${new Date().toISOString()}] execution cancellation unavailable: ${error instanceof Error ? error.message : String(error)}`);
      }
    }));
    await Promise.all([...this.runningTestWorkflows].map(async (workflowId) => {
      try {
        const workflow = await this.client.cancelAutonomousTests(workflowId);
        this.post({ type: "testWorkflow", workflow });
      } catch (error: unknown) {
        this.output.appendLine(`[Mantis ${new Date().toISOString()}] test cancellation unavailable: ${error instanceof Error ? error.message : String(error)}`);
      }
    }));
    this.runningTestWorkflows.clear();
    this.post({ type: "busy", value: false });
  }

  private async showHistory(): Promise<void> {
    // const conversations = await this.client.listConversations(this.workspaceId);
    // History is durable application data.  Do not hide saved chats merely
    // because the workspace registration ID changed after a backend restart.
    const conversations = await this.client.listConversations();
    this.post({ type: "historyList", conversations });
  }

  private async runGeneratedTests(workflowId: string): Promise<Record<string, unknown>> {
    return this.client.runAutonomousTests(workflowId);
  }

  private async openConversation(conversationId: string): Promise<void> {
    // const conversation = await this.client.getConversation(conversationId, this.workspaceId);
    // if (this.workspaceId && conversation.workspace_id !== this.workspaceId) throw new Error("Conversation belongs to a different workspace.");
    // this.conversationId = conversation.conversation_id;
    const conversation = await this.client.getConversation(conversationId);
    if (this.workspaceId && conversation.workspace_id && conversation.workspace_id !== this.workspaceId) {
      throw new Error("Conversation belongs to a different workspace.");
    }
    this.conversationId = conversationId;
    this.post({ type: "historyLoaded", conversation });
    await this.restoreProposalCards();
    await this.restorePlans();
    await this.restoreTestWorkflows();
    if (this.usageRequested) await this.showUsage();
    this.reveal();
  }

  // private async renameConversation(conversationId: string, title: string): Promise<void> {
  //   if (!title.trim()) throw new Error("Conversation title cannot be empty.");
  //   await this.client.renameConversation(conversationId, title.trim(), this.workspaceId);
  //   await this.showHistory();
  // }

  // private async deleteConversation(conversationId: string): Promise<void> {
  //   const conversation = await this.client.getConversation(conversationId);
  //   const choice = await vscode.window.showWarningMessage(
  //     `Delete "${conversation.title}"?`,
  //     { modal: true },
  //     "Delete",
  //     "Cancel",
  //   );
  //   if (choice !== "Delete") return;
  //   await this.client.deleteConversation(conversationId, this.workspaceId);
  //   if (this.conversationId === conversationId) {
  //     this.conversationId = undefined;
  //     this.post({ type: "newChat" });
  //   }
  //   await this.showHistory();
  // }

  /*
    Retained as a named fallback for callers that used the old QuickPick flow.
  */
  private async showHistoryQuickPickLegacy(): Promise<void> {
    const conversations = await this.client.listConversations();
    if (!conversations.length) { vscode.window.showInformationMessage("No Mantis conversations found."); return; }
    const picked = await vscode.window.showQuickPick(conversations.map((item) => ({ label: item.title, description: item.updated_at, item })));
    if (!picked) return;
    this.conversationId = picked.item.conversation_id;
    const conversation = await this.client.getConversation(this.conversationId);
    this.post({ type: "historyLoaded", conversation });
    await this.restoreProposalCards();
    await this.restorePlans();
    await this.restoreTestWorkflows();
    if (this.usageRequested) await this.showUsage();
    this.reveal();
  }

  private async renameConversation(conversationId: string, title: string): Promise<void> {
    if (!title.trim()) throw new Error("Conversation title cannot be empty.");
    await this.client.renameConversation(conversationId, title.trim(), this.workspaceId);
    await this.showHistory();
  }

  private async deleteConversation(conversationId: string): Promise<void> {
    const conversation = await this.client.getConversation(conversationId, this.workspaceId);
    const choice = await vscode.window.showWarningMessage(`Delete "${conversation.title}"?`, { modal: true }, "Delete", "Cancel");
    if (choice !== "Delete") return;
    await this.client.deleteConversation(conversationId, this.workspaceId);
    if (this.conversationId === conversationId) this.newChat();
    await this.showHistory();
  }

  private async showUsage(): Promise<void> {
    try {
      const snapshot = await this.client.spending();
      this.post({ type: "usage", snapshot });
    } catch (error: unknown) {
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] usage unavailable: ${error instanceof Error ? error.message : String(error)}`);
      this.post({ type: "usageError", message: "Usage data is unavailable while the backend is disconnected." });
    }
  }

  private async restoreProposalCards(): Promise<void> {
    if (!this.workspaceId || !this.conversationId) return;
    try {
      const proposals = await this.client.listEditProposals(this.workspaceId, this.conversationId);
      for (const proposal of proposals) {
        this.proposals.set(proposal.task_id, proposal);
        this.post({ type: "proposal", proposal });
      }
    } catch (error: unknown) {
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] proposal restore unavailable: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  private async restorePlans(): Promise<void> {
    if (!this.workspaceId) return;
    try {
      const plans = await this.client.listPlans(this.workspaceId, this.conversationId);
      for (const plan of plans) {
        this.plans.set(plan.plan_id, plan);
        this.post({ type: "plan", plan });
      }
      const executions = await this.client.listExecutions(this.workspaceId, this.conversationId);
      for (const execution of executions) {
        this.executions.set(execution.execution_id, execution);
        this.post({ type: "execution", execution });
        this.postExecutionActivity(execution);
        if (["PENDING", "READY", "RUNNING", "WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER", "PAUSED"].includes(execution.status)) this.watchExecution(execution.execution_id);
      }
    } catch (error: unknown) {
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] plan restore unavailable: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  private async restoreTestWorkflows(): Promise<void> {
    if (!this.workspaceId) return;
    try {
      const workflows = await this.client.listAutonomousTests(this.workspaceId, this.conversationId);
      for (const workflow of workflows) {
        const proposalTaskId = typeof workflow.proposal_task_id === "string" ? workflow.proposal_task_id : undefined;
        const proposal = proposalTaskId ? this.proposals.get(proposalTaskId) : undefined;
        const applied = Boolean(proposal && proposal.changes.length > 0 && proposal.changes.every((change) => change.status === "applied"));
        this.post({ type: "testWorkflow", workflow: applied ? { ...workflow, status: "awaiting_test_approval" } : workflow });
      }
    } catch (error: unknown) {
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] autonomous test restore unavailable: ${error instanceof Error ? error.message : String(error)}`);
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
    const systemMessage = result.metadata?.system_message === true;
    const backendOffline = this.backend.currentStatus.offlineTestMode || this.backend.currentStatus.provider === "mock";
    const resultProvider = String(result.provider ?? "").toLowerCase();
    const resultModel = String(result.model_used ?? "").toLowerCase();
    const isMockResult = resultProvider === "mock" || resultProvider === "mockprovider" || resultModel === "mock" || resultModel.startsWith("mock/");
    if (isMockResult && !backendOffline) {
      this.post({ type: "error", message: "Live provider returned a mock response; request was rejected." });
      return;
    }
    const offline = backendOffline || isMockResult;
    this.post({
      type: "assistant",
      content: result.answer,
      ...(systemMessage ? {} : { model: result.model_used, provider: isMockResult ? "mock" : (result.provider ?? (offline ? "mock" : "agent")) }),
      offline: systemMessage ? false : offline,
      responseSource: systemMessage ? "system" : (offline ? "local" : "backend"),
      usage: result.usage,
      latencyMs: result.latency_ms,
      contextFiles: result.context_files,
      terminalAttachment: this.terminalAttachment(result),
      systemMessage,
      context: result.metadata?.context,
    });
  }

  private terminalAttachment(result: ChatResult): { command: string; exitCode?: number } | undefined {
    const value = result.metadata?.terminal_attachment;
    if (!value || typeof value !== "object") return undefined;
    const attachment = value as { command?: unknown; exit_code?: unknown };
    if (typeof attachment.command !== "string" || !attachment.command) return undefined;
    return { command: attachment.command, ...(typeof attachment.exit_code === "number" ? { exitCode: attachment.exit_code } : {}) };
  }

  private post(message: Record<string, unknown>): void { void this.view?.webview.postMessage(message); }

  private html(webview: vscode.Webview): string {
    const nonce = randomUUID().replace(/-/g, "");
    const script = webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "dist", "webview", "main.js"));
    const style = webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "dist", "webview", "main.css"));
    return `<!doctype html><html><head><meta charset="UTF-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src ${webview.cspSource} data:; style-src ${webview.cspSource}; script-src 'nonce-${nonce}'; connect-src 'none';"><link rel="stylesheet" href="${style}"><title>Mantis</title></head><body><div id="root"></div><script nonce="${nonce}" src="${script}"></script></body></html>`;
  }
}
