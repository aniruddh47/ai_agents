import * as vscode from "vscode";
import { ChildProcessWithoutNullStreams, spawn } from "node:child_process";
import { createServer } from "node:net";
import { existsSync } from "node:fs";
import { join, dirname, isAbsolute, resolve } from "node:path";
import type { BackendState, BackendStatus } from "../types";
import { fetchWithTimeout } from "../client/http";

type Listener = (status: BackendStatus) => void;

function safeLog(value: string): string {
  return value
    .replace(/(?:sk-|gsk_|ghp_)[A-Za-z0-9_-]{8,}/g, "[redacted]")
    .replace(/(api[_-]?key|token|password|secret)\s*[:=]\s*[^\s]+/gi, "$1=[redacted]");
}

export class BackendManager implements vscode.Disposable {
  private child: ChildProcessWithoutNullStreams | undefined;
  private startPromise: Promise<BackendStatus> | undefined;
  private listeners = new Set<Listener>();
  private status: BackendStatus;
  private restartCount = 0;
  private processReady = false;

  public constructor(private readonly context: vscode.ExtensionContext, private readonly output: vscode.OutputChannel) {
    this.status = { state: "initializing", url: this.configUrl(), owned: false, offlineTestMode: this.offlineMode() };
  }

  public get url(): string { return this.status.url; }
  public get currentStatus(): BackendStatus { return { ...this.status }; }
  public onStatus(listener: Listener): vscode.Disposable { this.listeners.add(listener); return new vscode.Disposable(() => this.listeners.delete(listener)); }

  public async ensureStarted(): Promise<BackendStatus> {
    if (this.processReady) return this.currentStatus;
    if (this.startPromise) return this.startPromise;
    const deadline = Date.now() + this.startupDeadlineMs();
    this.log("Enter backend start.");
    this.startPromise = this.start(deadline)
      .catch((error: unknown) => {
        if (!this.isTerminalFailure()) {
          this.setStatus({ ...this.status, state: "failed", message: error instanceof Error ? error.message : String(error) });
        }
        throw error;
      })
      .finally(() => {
        this.log("Backend start promise settled.");
        this.startPromise = undefined;
      });
    return this.startPromise;
  }

  public async check(): Promise<BackendStatus> {
    const url = this.mode() === "existing" ? this.configUrl() : this.status.url;
    this.setStatus({ state: "connecting", url, owned: this.status.owned, offlineTestMode: this.offlineMode() });
    if (await this.isHealthy(url, this.healthRequestTimeoutMs())) {
      this.processReady = true;
      this.setStatus({ state: "waiting", url, owned: this.status.owned, offlineTestMode: this.offlineMode(), message: "Backend is healthy; authenticating session." });
    } else {
      this.processReady = false;
      this.setStatus({ state: "failed", url, owned: this.status.owned, offlineTestMode: this.offlineMode(), message: "Backend health check failed." });
    }
    return this.currentStatus;
  }

  public async restart(): Promise<BackendStatus> {
    await this.stop();
    this.restartCount = 0;
    return this.ensureStarted();
  }

  public async stop(timeoutMs = 3_000): Promise<void> {
    const child = this.child;
    this.child = undefined;
    this.processReady = false;
    if (!child || child.killed) {
      this.setStatus({ state: "stopped", url: this.status.url, owned: false, offlineTestMode: this.offlineMode(), message: "Backend is stopped." });
      return;
    }
    this.log("Stopping the Mantis backend process owned by this extension.");
    await new Promise<void>((resolveStop) => {
      const timer = setTimeout(() => { child.kill(); resolveStop(); }, timeoutMs);
      child.once("close", () => { clearTimeout(timer); resolveStop(); });
      child.kill();
    });
    this.setStatus({ state: "stopped", url: this.status.url, owned: false, offlineTestMode: this.offlineMode(), message: "Backend is stopped." });
  }

  public dispose(): void { void this.stop(); }

  private async start(deadline: number): Promise<BackendStatus> {
    this.log("Resolve backend root.");
    if (this.mode() === "existing") {
      const url = this.configUrl();
      this.log(`Resolved existing backend URL: ${url}`);
      this.setStatus({ state: "connecting", url, owned: false, offlineTestMode: this.offlineMode() });
      if (await this.waitForHealth(url, deadline)) {
        this.processReady = true;
        this.log("Health check successful.");
        this.setStatus({ state: "waiting", url, owned: false, offlineTestMode: this.offlineMode(), message: "Backend is healthy; authenticating session." });
        return this.currentStatus;
      }
      const message = "Configured existing backend is unavailable.";
      this.setStatus({ state: "failed", url, owned: false, offlineTestMode: this.offlineMode(), message });
      throw new Error(message);
    }

    const installation = this.installationDirectory();
    this.log(`Resolved backend root: ${installation}`);
    const python = this.pythonPath(installation);
    this.log(`Resolved Python executable: ${python}`);
    if (!existsSync(installation)) {
      const message = `Mantis backend directory was not found: ${installation}`;
      this.setStatus({ state: "configuration-required", url: this.configUrl(), owned: false, offlineTestMode: this.offlineMode(), message });
      throw new Error(message);
    }
    if (!existsSync(python)) {
      const message = `Trusted Python interpreter was not found: ${python}`;
      this.setStatus({ state: "python-unavailable", url: this.configUrl(), owned: false, offlineTestMode: this.offlineMode(), message });
      throw new Error(message);
    }

    const port = await this.withDeadline(this.freePort(this.configPort()), deadline, "port selection");
    const url = `http://127.0.0.1:${port}`;
    this.log(`Backend port selected: ${port}`);
    this.setStatus({ state: "starting", url, owned: true, offlineTestMode: this.offlineMode(), message: "Starting trusted local backend." });
    const env: NodeJS.ProcessEnv = { ...process.env, PYTHONUNBUFFERED: "1" };
    if (this.offlineMode()) {
      env.ANTHROPIC_LIVE_CALLS_ENABLED = "false";
      env.ALLOW_PAID_MODELS = "false";
      env.ANTHROPIC_MAX_REQUEST_COST_USD = "0";
      env.ANTHROPIC_MAX_SESSION_COST_USD = "0";
      env.ANTHROPIC_MAX_DAILY_COST_USD = "0";
      env.ANTHROPIC_MAX_TOTAL_COST_USD = "0";
      env.ANTHROPIC_CROSS_PROVIDER_FALLBACK = "false";
      env.MANTIS_WORKER_PROVIDER = "mock";
      env.MANTIS_OFFLINE_MODE = "1";
    }
    // globalStorageUri plus the extension-host PID keeps no-folder and
    // multi-window sessions separate while allowing a restart in the same
    // window to recover its own local state.
    const storage = join(this.context.globalStorageUri.fsPath, `instance-${process.pid}`);
    env.LOCALAPPDATA = join(storage, "localappdata");
    env.MANTIS_RUN_DB_PATH = join(storage, "runs.sqlite3");
    const child = spawn(python, ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", String(port)], {
      cwd: installation,
      env,
      windowsHide: true,
      stdio: "pipe"
    });
    this.child = child;
    this.log("Spawn confirmed.");
    this.log(`Backend process spawned (pid ${child.pid ?? "unknown"}).`);
    child.stdout.on("data", (data: Buffer) => this.log(`[backend] ${data.toString().trimEnd()}`));
    child.stderr.on("data", (data: Buffer) => this.log(`[backend] ${data.toString().trimEnd()}`));
    child.once("error", (error) => this.log(`[backend process error] ${error.message}`));
    child.once("close", (code) => {
      if (this.child !== child) return;
      this.child = undefined;
      this.processReady = false;
      this.setStatus({ state: this.automaticRestart() && this.restartCount < this.maxRestartAttempts() ? "reconnecting" : "failed", url, owned: false, offlineTestMode: this.offlineMode(), message: `Backend exited with code ${code ?? "unknown"}.` });
      if (this.automaticRestart() && this.restartCount < this.maxRestartAttempts()) {
        this.restartCount += 1;
        const attempt = this.restartCount;
        const delay = Math.min(4_000, 500 * (2 ** (attempt - 1)));
        this.log(`Scheduling backend restart attempt ${attempt}/${this.maxRestartAttempts()} in ${delay}ms.`);
        setTimeout(() => void this.ensureStarted().catch((error: unknown) => this.log(`[restart failed] ${String(error)}`)), delay);
      }
    });
    if (Date.now() >= deadline) {
      await this.stop(Math.min(1_000, this.shutdownTimeoutMs()));
      throw new Error("Mantis backend startup deadline expired before readiness polling.");
    }
    this.log("Begin readiness polling.");
    if (await this.waitForHealth(url, deadline)) {
      this.restartCount = 0;
      this.processReady = true;
      this.log("Health check successful.");
      this.setStatus({ state: "waiting", url, owned: true, offlineTestMode: this.offlineMode(), message: "Backend health check passed; authenticating session." });
      return this.currentStatus;
    }
    await this.stop(Math.min(1_000, this.shutdownTimeoutMs()));
    const message = "Mantis backend did not become ready before the startup timeout.";
    this.setStatus({ state: "failed", url, owned: false, offlineTestMode: this.offlineMode(), message });
    throw new Error(message);
  }

  private async waitForHealth(url: string, deadline: number): Promise<boolean> {
    const interval = this.healthPollIntervalMs();
    let attempt = 0;
    while (Date.now() < deadline) {
      attempt += 1;
      this.log(`Health request attempt ${attempt}.`);
      const requestTimeout = Math.min(this.healthRequestTimeoutMs(), Math.max(1, deadline - Date.now()));
      if (await this.isHealthy(url, requestTimeout)) return true;
      const remaining = deadline - Date.now();
      if (remaining <= 0) break;
      await new Promise((resolveWait) => setTimeout(resolveWait, Math.min(interval, remaining)));
    }
    this.log("Readiness deadline expired.");
    return false;
  }

  private async isHealthy(url: string, timeoutMs: number): Promise<boolean> {
    const controller = new AbortController();
    this.log(`Health request started (timeout=${timeoutMs}ms).`);
    try {
      const response = await fetchWithTimeout(`${url}/health`, { signal: controller.signal }, timeoutMs);
      await response.arrayBuffer().catch(() => undefined);
      this.log(`Health response received: HTTP ${response.status}.`);
      return response.ok;
    } catch (error: unknown) {
      this.log(`Health request failed: ${error instanceof Error ? error.message : String(error)}`);
      return false;
    } finally { controller.abort(); }
  }

  private async freePort(preferred: number): Promise<number> {
    if (await this.portAvailable(preferred)) return preferred;
    const server = createServer();
    await new Promise<void>((resolveListen, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", () => resolveListen()); });
    const address = server.address();
    const port = typeof address === "object" && address ? address.port : preferred;
    await new Promise<void>((resolveClose) => server.close(() => resolveClose()));
    return port;
  }

  private async portAvailable(port: number): Promise<boolean> {
    const server = createServer();
    return new Promise((resolveAvailable) => {
      server.once("error", () => resolveAvailable(false));
      server.listen(port, "127.0.0.1", () => server.close(() => resolveAvailable(true)));
    });
  }

  private mode(): "managed" | "existing" { return String(this.configuration<string>("mode", "managed")) === "existing" ? "existing" : "managed"; }
  private offlineMode(): boolean { return this.configuration("offlineTestMode", true); }
  private automaticRestart(): boolean { return this.configuration("automaticRestart", true); }
  private maxRestartAttempts(): number { return this.configuration("maxAutomaticRestartAttempts", 3); }
  public startupDeadlineMs(): number { return Math.max(1_000, Number(this.configuration("startupTimeoutSeconds", 60)) * 1_000); }
  private healthPollIntervalMs(): number { return Math.max(100, Number(this.configuration("healthCheckIntervalSeconds", 0.5)) * 1_000); }
  private healthRequestTimeoutMs(): number { return Math.max(100, Number(this.configuration("healthRequestTimeoutMilliseconds", 3_000))); }
  private shutdownTimeoutMs(): number { return Math.max(100, Number(this.configuration("shutdownTimeoutMilliseconds", 3_000))); }
  private configPort(): number { return this.configuration("port", 8001); }
  private configUrl(): string { return String(this.configuration("url", "http://127.0.0.1:8001")).replace(/\/$/, ""); }
  private installationDirectory(): string {
    const configured = String(this.configuration("installationDirectory", "")).trim();
    if (configured) {
      const base = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? dirname(this.context.extensionPath);
      return resolve(isAbsolute(configured) ? configured : join(base, configured));
    }
    const workspaceRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (workspaceRoot && existsSync(join(workspaceRoot, "backend", "main.py"))) return resolve(workspaceRoot);
    let candidate = resolve(dirname(this.context.extensionPath));
    for (let depth = 0; depth < 5; depth += 1) {
      if (existsSync(join(candidate, "backend", "main.py"))) return candidate;
      const parent = dirname(candidate);
      if (parent === candidate) break;
      candidate = parent;
    }
    return resolve(dirname(this.context.extensionPath));
  }
  private pythonPath(installation: string): string {
    const configured = String(this.configuration("pythonPath", "")).trim();
    return configured ? (isAbsolute(configured) ? configured : resolve(installation, configured)) : join(installation, ".venv", "Scripts", "python.exe");
  }
  private configuration<T>(key: string, fallback: T): T { return vscode.workspace.getConfiguration("mantis.backend").get<T>(key, fallback); }
  public setConnectionState(state: BackendStatus["state"], message?: string, provider?: string): void {
    this.setStatus({ ...this.status, state, message, provider });
  }

  public isProcessReady(): boolean { return this.processReady; }

  private log(message: string): void { this.output.appendLine(`[Mantis ${new Date().toISOString()}] ${safeLog(message)}`); }
  private isTerminalFailure(): boolean { return this.status.state === "failed" || this.status.state === "stopped" || this.status.state === "python-unavailable" || this.status.state === "configuration-required"; }
  private async withDeadline<T>(operation: Promise<T>, deadline: number, label: string): Promise<T> {
    const remaining = deadline - Date.now();
    if (remaining <= 0) throw new Error(`Mantis startup deadline expired during ${label}.`);
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      return await Promise.race([
        operation,
        new Promise<T>((_, reject) => { timer = setTimeout(() => reject(new Error(`Mantis startup deadline expired during ${label}.`)), remaining); })
      ]);
    } finally {
      if (timer) clearTimeout(timer);
    }
  }
  private setStatus(next: BackendStatus): void {
    if (this.status.state !== next.state || this.status.message !== next.message) this.log(`${next.state}: ${next.message ?? ""}`.trim());
    this.status = next;
    for (const listener of this.listeners) listener(this.currentStatus);
  }
}
