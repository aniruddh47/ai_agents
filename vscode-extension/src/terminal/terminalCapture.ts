import * as vscode from "vscode";
import * as path from "node:path";
import { realpathSync } from "node:fs";

export interface CapturedTerminalOutput {
  command: string;
  output: string;
  exitCode?: number;
  cwd: string;
  terminalName: string;
}

export interface TerminalCaptureDiagnostics {
  build: string;
  enabled: boolean;
  startEvents: number;
  endEvents: number;
  startListenerAttached: boolean;
  endListenerAttached: boolean;
  integrationListenerAttached: boolean;
  listenerRegistration: string;
  shellIntegrationAvailable: boolean;
  capturedCommands: number;
  lastFilterReason: string;
  lastCwd?: string;
  lastWorkspace?: string;
  lastExitCode?: number;
  lastClipboardRestoreSucceeded?: boolean;
  activeTerminalName?: string;
  lastReadTerminal?: string;
  lastCaptureMethod?: "shell-events" | "terminal-selection";
  fallbackAttempts: number;
  fallbackCaptured: number;
}

const MAX_COMMANDS = 5;
const MAX_OUTPUT_CHARS = 12_000;

type PendingCapture = { command: string; cwd: string; terminalName: string; chunks: string[]; done?: Promise<void> };
type TerminalWindowEvents = {
  onDidStartTerminalShellExecution?: (listener: (event: vscode.TerminalShellExecutionStartEvent) => void) => vscode.Disposable;
  onDidEndTerminalShellExecution?: (listener: (event: vscode.TerminalShellExecutionEndEvent) => void) => vscode.Disposable;
  onDidChangeTerminalShellIntegration?: (listener: (event: { terminal: vscode.Terminal; shellIntegration: vscode.TerminalShellIntegration }) => void) => vscode.Disposable;
};

/** Keep terminal capture deliberately narrow: it is only for questions about a terminal/error. */
export function asksAboutTerminalOrError(value: string): boolean {
  const normalized = value.toLowerCase();
  return /\b(terminal|console|command prompt|powershell|cmd|shell)\b/.test(normalized)
    || /\b(error|exception|failed|failure|problem|issue|traceback|why)\b/.test(normalized);
}

export function stripAnsi(value: string): string {
  return value
    .replace(/[\u001B\u009B][[\]()#;?]*(?:(?:(?:[a-zA-Z\d]*(?:;[-a-zA-Z\d/#&.:=?%@~_]+)*)?\u0007)|(?:(?:\d{1,4}(?:;\d{0,4})*)?[\dA-PR-TZcf-nq-uy=><~]))/g, "")
    .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, "");
}

/** Redaction is intentionally conservative; the backend redacts again before model use. */
export function redactTerminalSecrets(value: string): string {
  let redacted = value;
  redacted = redacted.replace(/\b(?:sk-[A-Za-z0-9_-]{12,}|gsk_[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_-]{12,}|xox[baprs]-[A-Za-z0-9-]{12,}|AKIA[0-9A-Z]{12,})\b/g, "[redacted]");
  redacted = redacted.replace(/((?:api[_-]?key|access[_-]?token|auth[_-]?token|token|password|passwd|secret|authorization)\s*[=:]\s*)(["']?)([^\s"'`,;}]+)(\2)/gi, (_match, prefix: string, quote: string, secret: string) => {
    if (secret.toLowerCase() === "[redacted]") return `${prefix}${quote}${secret}${quote}`;
    return `${prefix}${quote}[redacted]${quote}`;
  });
  return redacted;
}

function tail(value: string, limit = MAX_OUTPUT_CHARS): string {
  if (value.length <= limit) return value;
  return `[...terminal output truncated; kept last ${limit} characters...]\n${value.slice(-limit)}`;
}

function canonical(value: string): string {
  let resolved = path.resolve(value);
  try { resolved = realpathSync.native(resolved); } catch { /* an in-flight terminal cwd may not exist anymore */ }
  const normalized = path.normalize(resolved).replace(/[\\/]$/, "");
  return process.platform === "win32" ? normalized.toLowerCase() : normalized;
}

function isInside(child: string, root: string): boolean {
  const relative = path.relative(canonical(root), canonical(child));
  return relative === "" || (relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative));
}

/**
 * Captures shell-integration output only in memory. It is created during extension
 * activation so commands run before the Mantis view opens are still observable.
 */
export class TerminalCapture implements vscode.Disposable {
  private readonly pending = new Map<vscode.TerminalShellExecution, PendingCapture>();
  private readonly records: CapturedTerminalOutput[] = [];
  private readonly disposables: vscode.Disposable[] = [];
  private readonly state: TerminalCaptureDiagnostics;

  public constructor(private readonly output: vscode.OutputChannel, build = "unknown") {
    this.state = {
      build,
      enabled: this.enabled(),
      startEvents: 0,
      endEvents: 0,
      startListenerAttached: false,
      endListenerAttached: false,
      integrationListenerAttached: false,
      listenerRegistration: "registering",
      shellIntegrationAvailable: vscode.window.terminals.some((terminal) => Boolean(terminal.shellIntegration)),
      capturedCommands: 0,
      lastFilterReason: "No terminal shell execution observed yet.",
      fallbackAttempts: 0,
      fallbackCaptured: 0,
      lastClipboardRestoreSucceeded: undefined,
    };
    this.registerListeners();
  }

  public diagnostics(workspacePath?: string): TerminalCaptureDiagnostics & { currentWorkspace?: string } {
    return { ...this.state, enabled: this.enabled(), currentWorkspace: workspacePath };
  }

  public dispose(): void {
    for (const disposable of this.disposables) disposable.dispose();
    this.log(`listener disposal: count=${this.disposables.length}`);
    this.pending.clear();
    this.records.length = 0;
  }

  public async latestFor(task: string, workspacePath: string | undefined): Promise<CapturedTerminalOutput | undefined> {
    if (!this.enabled() || !workspacePath || !asksAboutTerminalOrError(task)) return undefined;
    const workspace = canonical(workspacePath);
    const record = this.records.find((item) => canonical(item.cwd) === workspace || isInside(item.cwd, workspace));
    if (record) return record;
    return this.captureActiveTerminalBuffer(workspacePath);
  }

  private async captureActiveTerminalBuffer(workspacePath: string): Promise<CapturedTerminalOutput | undefined> {
    this.state.fallbackAttempts += 1;
    const terminal = vscode.window.activeTerminal;
    if (!terminal) {
      this.state.activeTerminalName = undefined;
      this.state.lastReadTerminal = undefined;
      this.state.lastFilterReason = "No accepted shell event and no active terminal for the output fallback.";
      return undefined;
    }
    this.state.activeTerminalName = terminal.name;
    const terminalCwd = this.terminalCwd(terminal);
    if (terminalCwd && !isInside(terminalCwd, workspacePath)) {
      this.state.lastFilterReason = `Fallback dropped: active terminal cwd is outside workspace (${canonical(terminalCwd)}).`;
      return undefined;
    }
    // Python Run terminals can have no shellIntegration cwd even though their
    // visible buffer belongs to the active workspace. Keep the workspace as
    // provenance in that case and make the uncertainty explicit in diagnostics.
    const cwd = terminalCwd ?? workspacePath;
    this.state.lastCwd = terminalCwd ? canonical(terminalCwd) : undefined;
    this.state.lastWorkspace = canonical(workspacePath);
    if (!terminalCwd) {
      this.state.lastFilterReason = `Reading active terminal ${terminal.name}; terminal cwd is unknown, so workspace provenance is used.`;
      this.log(`fallback scope: terminal=${terminal.name} cwd=unknown workspace=${canonical(workspacePath)}`);
    }
    const previousClipboard = await vscode.env.clipboard.readText();
    try {
      // When shell execution events are missing, copy the active terminal's
      // buffer. This also works for Python Run terminals that use sendText.
      // Keep only the tail so old scrollback cannot dominate the prompt.
      await vscode.env.clipboard.writeText("");
      terminal.show();
      await vscode.commands.executeCommand("workbench.action.terminal.selectAll");
      await vscode.commands.executeCommand("workbench.action.terminal.copySelection");
      const copied = await this.waitForClipboardOutput();
      await vscode.commands.executeCommand("workbench.action.terminal.clearSelection");
      const output = tail(redactTerminalSecrets(stripAnsi(copied)).trim());
      if (!output) {
        this.state.lastFilterReason = "Shell events were not emitted; active terminal selection copy returned no text.";
        this.log(`fallback result: terminal=${terminal.name} selection copy returned no text`);
        return undefined;
      }
      const record: CapturedTerminalOutput = { command: "active terminal buffer", output, cwd, terminalName: terminal.name };
      this.records.unshift(record);
      if (this.records.length > MAX_COMMANDS) this.records.length = MAX_COMMANDS;
      this.state.capturedCommands = this.records.length;
      this.state.fallbackCaptured += 1;
      this.state.lastCaptureMethod = "terminal-selection";
      this.state.lastReadTerminal = terminal.name;
      this.state.lastFilterReason = `Captured redacted terminal tail from ${terminal.name} via selectAll/copySelection.`;
      this.log(`fallback result: captured redacted terminal tail terminal=${terminal.name} method=selection`);
      return record;
    } catch (error: unknown) {
      this.state.lastFilterReason = `Terminal output fallback failed: ${error instanceof Error ? error.message : "VS Code command unavailable"}.`;
      this.log(`fallback result: failed before output capture (${error instanceof Error ? error.message : "unknown error"})`);
      return undefined;
    } finally {
      try { await vscode.commands.executeCommand("workbench.action.terminal.clearSelection"); } catch { /* Selection cleanup is best effort. */ }
      try {
        await vscode.env.clipboard.writeText(previousClipboard);
        this.state.lastClipboardRestoreSucceeded = true;
        this.log("fallback clipboard restore: succeeded");
      } catch (error: unknown) {
        this.state.lastClipboardRestoreSucceeded = false;
        this.log(`fallback clipboard restore: failed (${error instanceof Error ? error.message : "unknown error"})`);
      }
    }
  }

  private async waitForClipboardOutput(): Promise<string> {
    const attempts = 20;
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      const copied = await vscode.env.clipboard.readText();
      if (copied.trim()) return copied;
      if (attempt < attempts - 1) await new Promise<void>((resolve) => setTimeout(resolve, 50));
    }
    return "";
  }

  private registerListeners(): void {
    const events = vscode.window as typeof vscode.window & TerminalWindowEvents;
    this.registerListener(
      "onDidStartTerminalShellExecution",
      events.onDidStartTerminalShellExecution,
      (event) => this.started(event),
      "startListenerAttached",
    );
    this.registerListener(
      "onDidEndTerminalShellExecution",
      events.onDidEndTerminalShellExecution,
      (event) => this.ended(event),
      "endListenerAttached",
    );
    this.registerListener(
      "onDidChangeTerminalShellIntegration",
      events.onDidChangeTerminalShellIntegration,
      ({ terminal, shellIntegration }) => {
        this.state.shellIntegrationAvailable = Boolean(shellIntegration);
        this.log(`shellIntegration changed terminal=${terminal.name} available=${this.state.shellIntegrationAvailable}`);
      },
      "integrationListenerAttached",
    );
    const attached = [
      this.state.startListenerAttached ? "start" : "start-missing",
      this.state.endListenerAttached ? "end" : "end-missing",
      this.state.integrationListenerAttached ? "integration" : "integration-missing",
    ];
    this.state.listenerRegistration = attached.join(",");
    this.log(`listener registration summary: ${this.state.listenerRegistration} activation_terminals=${vscode.window.terminals.length} shell_integration=${this.state.shellIntegrationAvailable}`);
  }

  private registerListener<T>(
    name: string,
    register: ((listener: (event: T) => void) => vscode.Disposable) | undefined,
    listener: (event: T) => void,
    stateKey: "startListenerAttached" | "endListenerAttached" | "integrationListenerAttached",
  ): void {
    if (typeof register !== "function") {
      this.log(`listener registration: ${name}=not-attached api-unavailable`);
      return;
    }
    try {
      const disposable = register(listener);
      if (!disposable || typeof disposable.dispose !== "function") {
        this.log(`listener registration: ${name}=not-attached invalid-disposable`);
        return;
      }
      this.disposables.push(disposable);
      this.state[stateKey] = true;
      this.log(`listener registration: ${name}=attached`);
    } catch (error: unknown) {
      this.log(`listener registration: ${name}=not-attached error=${error instanceof Error ? error.message : "unknown error"}`);
    }
  }

  private terminalCwd(terminal: vscode.Terminal): string | undefined {
    const shellCwd = terminal.shellIntegration?.cwd?.fsPath;
    if (shellCwd) return shellCwd;
    const configured = terminal.creationOptions as { cwd?: string | vscode.Uri };
    return typeof configured.cwd === "string" ? configured.cwd : configured.cwd?.fsPath;
  }

  private enabled(): boolean {
    return vscode.workspace.getConfiguration("mantis").get<boolean>("terminalCapture.enabled", true);
  }

  private started(event: vscode.TerminalShellExecutionStartEvent): void {
    this.state.startEvents += 1;
    this.state.shellIntegrationAvailable = Boolean(event.shellIntegration);
    this.state.enabled = this.enabled();
    if (!this.enabled()) {
      this.state.lastFilterReason = "Capture disabled by mantis.terminalCapture.enabled.";
      this.log(`start event observed shellIntegration=true enabled=false`);
      return;
    }
    if (!event.execution.cwd?.fsPath) {
      this.state.lastFilterReason = "Dropped: shell integration did not report a working directory.";
      this.log(`start event observed shellIntegration=${this.state.shellIntegrationAvailable} cwd=missing`);
      return;
    }
    const cwd = event.execution.cwd.fsPath;
    const workspace = vscode.workspace.getWorkspaceFolder(event.execution.cwd);
    this.state.lastCwd = canonical(cwd);
    this.state.lastWorkspace = workspace ? canonical(workspace.uri.fsPath) : undefined;
    if (!workspace) {
      this.state.lastFilterReason = `Dropped: cwd is not inside a VS Code workspace (${canonical(cwd)}).`;
      this.log(`start event observed shellIntegration=${this.state.shellIntegrationAvailable} cwd=${canonical(cwd)} workspace=none`);
      return;
    }
    if (!isInside(cwd, workspace.uri.fsPath)) {
      this.state.lastFilterReason = `Dropped: cwd is outside workspace (${canonical(cwd)} vs ${canonical(workspace.uri.fsPath)}).`;
      this.log(`start event observed shellIntegration=${this.state.shellIntegrationAvailable} cwd=${canonical(cwd)} workspace=${canonical(workspace.uri.fsPath)} inside=false`);
      return;
    }
    this.state.activeTerminalName = event.terminal.name;
    const pending: PendingCapture = { command: redactTerminalSecrets(event.execution.commandLine.value), cwd, terminalName: event.terminal.name, chunks: [] };
    this.pending.set(event.execution, pending);
    this.state.lastFilterReason = "Accepted: reading terminal output.";
    this.log(`start event accepted shellIntegration=${this.state.shellIntegrationAvailable} cwd=${canonical(cwd)}`);
    pending.done = this.read(event.execution, pending);
  }

  private async read(execution: vscode.TerminalShellExecution, pending: PendingCapture): Promise<void> {
    try {
      for await (const chunk of execution.read()) {
        const cleaned = redactTerminalSecrets(stripAnsi(chunk));
        pending.chunks.push(cleaned);
        const combined = pending.chunks.join("");
        pending.chunks = [tail(combined)];
      }
    } catch {
      // Shell integration can end while the stream is closing. Partial output is valid.
    }
  }

  private ended(event: vscode.TerminalShellExecutionEndEvent): void {
    this.state.endEvents += 1;
    const pending = this.pending.get(event.execution);
    if (!pending) {
      this.state.lastFilterReason = "End event observed, but no accepted start event was retained.";
      this.log(`end event observed exitCode=${event.exitCode ?? "unknown"} pending=false`);
      return;
    }
    this.pending.delete(event.execution);
    this.state.lastExitCode = event.exitCode;
    this.log(`end event observed exitCode=${event.exitCode ?? "unknown"} pending=true`);
    void (pending.done ?? Promise.resolve()).then(() => {
      const output = tail(redactTerminalSecrets(stripAnsi(pending.chunks.join(""))).trim());
      if (!output) {
        this.state.lastFilterReason = "End event retained no output.";
        return;
      }
      this.records.unshift({
        command: pending.command || "(command not reported)",
        output,
        exitCode: event.exitCode,
        cwd: pending.cwd,
        terminalName: pending.terminalName,
      });
      if (this.records.length > MAX_COMMANDS) this.records.length = MAX_COMMANDS;
      this.state.capturedCommands = this.records.length;
      this.state.lastCaptureMethod = "shell-events";
      this.state.lastReadTerminal = pending.terminalName;
      this.state.lastFilterReason = "Captured: redacted terminal output is available for terminal/error questions.";
    });
  }

  private log(message: string): void {
    this.output.appendLine(`[terminal-capture ${new Date().toISOString()}] ${message}`);
  }
}
