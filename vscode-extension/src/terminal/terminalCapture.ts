import * as vscode from "vscode";
import * as path from "node:path";
import { realpathSync } from "node:fs";

export interface CapturedTerminalOutput {
  command: string;
  output: string;
  exitCode?: number;
  cwd: string;
}

export interface TerminalCaptureDiagnostics {
  build: string;
  enabled: boolean;
  startEvents: number;
  endEvents: number;
  shellIntegrationAvailable: boolean;
  capturedCommands: number;
  lastFilterReason: string;
  lastCwd?: string;
  lastWorkspace?: string;
  lastExitCode?: number;
}

const MAX_COMMANDS = 5;
const MAX_OUTPUT_CHARS = 12_000;

type PendingCapture = { command: string; cwd: string; chunks: string[]; done?: Promise<void> };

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
  private readonly disposables: vscode.Disposable[];
  private readonly state: TerminalCaptureDiagnostics;

  public constructor(private readonly output: vscode.OutputChannel, build = "unknown") {
    this.state = {
      build,
      enabled: this.enabled(),
      startEvents: 0,
      endEvents: 0,
      shellIntegrationAvailable: vscode.window.terminals.some((terminal) => Boolean(terminal.shellIntegration)),
      capturedCommands: 0,
      lastFilterReason: "No terminal shell execution observed yet.",
    };
    this.disposables = [
      vscode.window.onDidStartTerminalShellExecution((event) => this.started(event)),
      vscode.window.onDidEndTerminalShellExecution((event) => this.ended(event)),
      vscode.window.onDidChangeTerminalShellIntegration(({ terminal, shellIntegration }) => {
        this.state.shellIntegrationAvailable = Boolean(shellIntegration);
        this.log(`shellIntegration changed terminal=${terminal.name} available=${this.state.shellIntegrationAvailable}`);
      }),
    ];
  }

  public diagnostics(workspacePath?: string): TerminalCaptureDiagnostics & { currentWorkspace?: string } {
    return { ...this.state, enabled: this.enabled(), currentWorkspace: workspacePath };
  }

  public dispose(): void {
    for (const disposable of this.disposables) disposable.dispose();
    this.pending.clear();
    this.records.length = 0;
  }

  public latestFor(task: string, workspacePath: string | undefined): CapturedTerminalOutput | undefined {
    if (!this.enabled() || !workspacePath || !asksAboutTerminalOrError(task)) return undefined;
    const workspace = canonical(workspacePath);
    return this.records.find((record) => canonical(record.cwd) === workspace || isInside(record.cwd, workspace));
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
    const pending: PendingCapture = { command: redactTerminalSecrets(event.execution.commandLine.value), cwd, chunks: [] };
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
      });
      if (this.records.length > MAX_COMMANDS) this.records.length = MAX_COMMANDS;
      this.state.capturedCommands = this.records.length;
      this.state.lastFilterReason = "Captured: redacted terminal output is available for terminal/error questions.";
    });
  }

  private log(message: string): void {
    this.output.appendLine(`[terminal-capture ${new Date().toISOString()}] ${message}`);
  }
}
