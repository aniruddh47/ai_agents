import * as vscode from "vscode";
import { ChildProcessWithoutNullStreams, execFile, spawn } from "node:child_process";
import { createServer } from "node:net";
import { existsSync, readFileSync } from "node:fs";
import { join, dirname, isAbsolute, resolve } from "node:path";
import type { BackendState, BackendStatus } from "../types";
import { fetchWithTimeout, transportFor } from "../client/http";
import { BackendRuntimeRegistry, type AgentExecutionEngine, type RuntimeClaim, type RuntimeRecord } from "./runtimeRegistry";

type Listener = (status: BackendStatus) => void;

function safeLog(value: string): string {
  return value
    .replace(/(?:sk-|gsk_|ghp_)[A-Za-z0-9_-]{8,}/g, "[redacted]")
    .replace(/(api[_-]?key|token|password|secret)\s*[:=]\s*[^\s]+/gi, "$1=[redacted]");
}

function normalizeExecutionEngine(value: string | undefined): AgentExecutionEngine | undefined {
  const normalized = value?.trim().toLowerCase();
  return normalized === "legacy" || normalized === "agent_loop" ? normalized : undefined;
}

export function resolveExecutionEngine(installationDirectory: string, environment: NodeJS.ProcessEnv = process.env): AgentExecutionEngine {
  const environmentValue = normalizeExecutionEngine(environment.MANTIS_AGENT_EXECUTION_ENGINE);
  if (environmentValue) return environmentValue;
  try {
    const contents = readFileSync(join(installationDirectory, ".env"), "utf8");
    for (const line of contents.split(/\r?\n/)) {
      const match = /^\s*(MANTIS_AGENT_EXECUTION_ENGINE|agent_execution_engine)\s*=\s*(.*?)\s*$/.exec(line);
      if (!match) continue;
      const value = match[2].replace(/^(['"])(.*)\1$/, "$2").trim();
      return normalizeExecutionEngine(value) ?? "legacy";
    }
  } catch { /* a missing or unreadable .env uses the backend default */ }
  return "legacy";
}

export class BackendManager implements vscode.Disposable {
  private child: ChildProcessWithoutNullStreams | undefined;
  private startPromise: Promise<BackendStatus> | undefined;
  private listeners = new Set<Listener>();
  private status: BackendStatus;
  private restartCount = 0;
  private processReady = false;
  private lastHealthFailure: string | undefined;
  private startupErrorOutput: string | undefined;
  private readonly registry: BackendRuntimeRegistry;
  private runtimeClaim: RuntimeClaim | undefined;
  private heartbeatTimer: ReturnType<typeof setInterval> | undefined;
  private healthMonitorTimer: ReturnType<typeof setInterval> | undefined;
  private consecutiveHealthFailures = 0;
  private recoveryInProgress = false;
  private intentionalStop = false;
  private lastHealthyAt: string | undefined;

  public constructor(private readonly context: vscode.ExtensionContext, private readonly output: vscode.OutputChannel) {
    this.status = { state: "initializing", url: this.configUrl(), owned: false, offlineTestMode: this.offlineMode() };
    this.registry = new BackendRuntimeRegistry(this.registryPath(), (message) => this.log(message));
  }

  public get url(): string { return this.status.url; }
  public get currentStatus(): BackendStatus { return { ...this.status }; }
  public onStatus(listener: Listener): vscode.Disposable { this.listeners.add(listener); return new vscode.Disposable(() => this.listeners.delete(listener)); }

  public async ensureStarted(): Promise<BackendStatus> {
    if (this.processReady) return this.currentStatus;
    if (this.startPromise) return this.startPromise;
    this.intentionalStop = false;
    const deadline = Date.now() + this.startupDeadlineMs();
    this.log("Enter backend start.");
    this.startPromise = this.start(deadline)
      .catch(async (error: unknown) => {
        if (this.runtimeClaim && !this.processReady) {
          const failedClaim = this.runtimeClaim;
          this.runtimeClaim = undefined;
          await this.registry.release(failedClaim.record.runtimeId, failedClaim.leaseId, "startup failed");
          await this.registry.remove(failedClaim.record.runtimeId);
        }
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
      this.setStatus({ state: "failed", url, owned: this.status.owned, offlineTestMode: this.offlineMode(), message: `Backend health check failed${this.lastHealthFailure ? `: ${this.lastHealthFailure}` : "."}` });
    }
    return this.currentStatus;
  }

  public async restart(): Promise<BackendStatus> {
    await this.stop(3_000, "user requested restart");
    this.restartCount = 0;
    return this.ensureStarted();
  }

  public async stop(timeoutMs = 3_000, reason = "user requested shutdown"): Promise<void> {
    this.intentionalStop = true;
    this.clearRuntimeTimers();
    const child = this.child;
    this.child = undefined;
    this.processReady = false;
    const claim = this.runtimeClaim;
    this.runtimeClaim = undefined;
    let release: { lastLease: boolean; record?: RuntimeRecord } = { lastLease: true };
    if (claim) release = await this.registry.release(claim.record.runtimeId, claim.leaseId, reason);
    if ((!child || child.killed) && (!release.lastLease || !release.record?.backendPid)) {
      this.setStatus({ state: "stopped", url: this.status.url, owned: false, offlineTestMode: this.offlineMode(), message: "Backend is stopped." });
      return;
    }
    const record = release.record;
    this.log("Stopping the Mantis backend process owned by this extension.");
    if (release.lastLease && record) await this.terminateOwnedRuntime(record, child, timeoutMs);
    if (release.lastLease && record) await this.registry.remove(record.runtimeId);
    this.setStatus({ state: "stopped", url: this.status.url, owned: false, offlineTestMode: this.offlineMode(), message: "Backend is stopped." });
  }

  public dispose(): void { void this.stop(); }

  private async start(deadline: number): Promise<BackendStatus> {
    this.log("Resolve backend root.");
    if (this.mode() === "existing") {
      const url = this.configUrl();
      this.log(`Resolved existing backend URL: ${url}`);
      this.setStatus({ state: "connecting", url, owned: false, offlineTestMode: this.offlineMode() });
      if (await this.waitForHealth(url, deadline) && await this.validateRuntime(url, undefined, deadline)) {
        this.processReady = true;
        this.log("Health check successful.");
        this.lastHealthyAt = new Date().toISOString();
        this.setStatus({ state: "waiting", url, owned: false, offlineTestMode: this.offlineMode(), lastHealthyAt: this.lastHealthyAt, message: "Backend is healthy; authenticating session." });
        return this.currentStatus;
      }
      const message = `Configured existing backend is unavailable${this.lastHealthFailure ? `: ${this.lastHealthFailure}` : "."}`;
      this.setStatus({ state: "failed", url, owned: false, offlineTestMode: this.offlineMode(), message });
      throw new Error(message);
    }

    const installation = this.installationDirectory();
    this.log(`Resolved backend root: ${installation || "not configured"}`);
    if (!installation || !existsSync(join(installation, "backend", "main.py"))) {
      const message = "Mantis backend is not configured. Set the trusted 'Mantis: Backend Installation Directory' setting to the backend repository.";
      this.setStatus({ state: "configuration-required", url: this.configUrl(), owned: false, offlineTestMode: this.offlineMode(), message });
      throw new Error(message);
    }
    const python = this.pythonPath(installation);
    this.log(`Resolved Python executable: ${python}`);
    const executionEngine = resolveExecutionEngine(installation);
    this.log(`Resolved agent execution engine: ${executionEngine}.`);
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

    const claim = await this.withDeadline(this.registry.claim({
      installationDirectory: resolve(installation),
      pythonPath: resolve(python),
      offlineMode: this.offlineMode(),
      protocolVersion: "1",
      agentExecutionEngine: executionEngine,
    }), deadline, "runtime ownership");
    this.runtimeClaim = claim;
    if (claim.reused) {
      const url = claim.record.url;
      this.log(`Compatible backend runtime found: ${claim.record.runtimeId}.`);
      this.setStatus({ state: "connecting", url, owned: true, offlineTestMode: this.offlineMode(), runtimeId: claim.record.runtimeId, message: "Connecting to the compatible managed backend." });
      if (await this.waitForHealth(url, deadline) && await this.validateRuntime(url, claim.record.runtimeId, deadline, executionEngine)) {
        this.processReady = true;
        this.lastHealthyAt = new Date().toISOString();
        await this.registry.update(claim.record.runtimeId, { lifecycleState: "healthy" });
        this.setStatus({ state: "waiting", url, owned: true, offlineTestMode: this.offlineMode(), runtimeId: claim.record.runtimeId, lastHealthyAt: this.lastHealthyAt, message: "Shared backend is healthy; authenticating session." });
        this.startRuntimeTimers();
        return this.currentStatus;
      }
      await this.stop(Math.min(1_000, this.shutdownTimeoutMs()), "compatible runtime validation failed");
      throw new Error("A compatible managed backend was found but failed identity validation.");
    }
    const waitingForOwner = !claim.reused && claim.record.lifecycleState === "starting" && claim.record.ownerPid !== process.pid;
    if (waitingForOwner) {
      this.log(`Compatible backend startup already in progress: ${claim.record.runtimeId}.`);
      const shared = await this.waitForRuntimeRecord(claim.record.runtimeId, deadline);
      if (shared) {
        this.log(`Adopting backend runtime ${shared.runtimeId}.`);
        const url = shared.url;
        this.status = { state: "connecting", url, owned: true, offlineTestMode: this.offlineMode(), runtimeId: shared.runtimeId };
        if (await this.waitForHealth(url, deadline) && await this.validateRuntime(url, shared.runtimeId, deadline, executionEngine)) {
          this.processReady = true;
          this.lastHealthyAt = new Date().toISOString();
          this.setStatus({ state: "waiting", url, owned: true, offlineTestMode: this.offlineMode(), runtimeId: shared.runtimeId, lastHealthyAt: this.lastHealthyAt, message: "Shared backend is healthy; authenticating session." });
          this.startRuntimeTimers();
          return this.currentStatus;
        }
      }
      await this.stop(Math.min(1_000, this.shutdownTimeoutMs()), "shared startup failed");
      throw new Error("A compatible Mantis backend was starting but did not become healthy before the startup deadline.");
    }

    const port = await this.withDeadline(this.freePort(this.configPort()), deadline, "port selection");
    const url = `http://127.0.0.1:${port}`;
    this.log(`Backend port selected: ${port}`);
    this.setStatus({ state: "starting", url, owned: true, offlineTestMode: this.offlineMode(), runtimeId: claim.record.runtimeId, message: "Starting trusted local backend." });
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
    } else {
      // A previous offline launch must never leak its mock-provider switch into
      // a live restart. The live backend owns provider selection from .env.
      delete env.MANTIS_OFFLINE_MODE;
      delete env.MANTIS_WORKER_PROVIDER;
    }
    env.MANTIS_AGENT_EXECUTION_ENGINE = executionEngine;
    env.MANTIS_RUNTIME_INSTANCE_ID = claim.record.runtimeId;
    env.MANTIS_RUNTIME_PROTOCOL_VERSION = claim.record.protocolVersion;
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
    this.startupErrorOutput = undefined;
    const backendStartedAt = new Date().toISOString();
    await this.registry.update(claim.record.runtimeId, { backendPid: child.pid, servingPid: child.pid, backendStartedAt, port, url, lifecycleState: "starting" });
    this.log("Spawn confirmed.");
    this.log(`Backend process spawned (pid ${child.pid ?? "unknown"}).`);
    child.stdout.on("data", (data: Buffer) => this.log(`[backend] ${data.toString().trimEnd()}`));
    child.stderr.on("data", (data: Buffer) => {
      const output = safeLog(data.toString().trimEnd());
      this.log(`[backend] ${output}`);
      if (/(traceback|error|exception|failed|permission|postgres)/i.test(output)) {
        this.startupErrorOutput = output.slice(-2_000);
      }
    });
    child.once("error", (error) => this.log(`[backend process error] ${error.message}`));
    child.once("close", (code) => {
      if (this.child !== child) return;
      this.child = undefined;
      this.processReady = false;
      const recovering = !this.intentionalStop && this.automaticRestart() && this.restartCount < this.maxRestartAttempts();
      void this.registry.update(claim.record.runtimeId, { lifecycleState: recovering ? "reconnecting" : "stopping", lastShutdownReason: recovering ? `process exited (${code ?? "unknown"})` : "intentional shutdown" });
      this.setStatus({ state: recovering ? "reconnecting" : "failed", url, owned: !this.intentionalStop, offlineTestMode: this.offlineMode(), runtimeId: claim.record.runtimeId, recoveryAttempt: this.restartCount + 1, message: `Backend exited with code ${code ?? "unknown"}.` });
      if (recovering) {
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
      if (!await this.validateRuntime(url, claim.record.runtimeId, deadline, executionEngine)) {
        await this.stop(Math.min(1_000, this.shutdownTimeoutMs()), "runtime identity validation failed");
        throw new Error("Mantis backend identity or provider mode did not match the managed runtime.");
      }
      this.lastHealthyAt = new Date().toISOString();
      await this.registry.update(claim.record.runtimeId, { lifecycleState: "healthy", lastHeartbeat: this.lastHealthyAt });
      this.setStatus({ state: "waiting", url, owned: true, offlineTestMode: this.offlineMode(), runtimeId: claim.record.runtimeId, lastHealthyAt: this.lastHealthyAt, message: "Backend health check passed; authenticating session." });
      this.startRuntimeTimers();
      return this.currentStatus;
    }
    await this.stop(Math.min(1_000, this.shutdownTimeoutMs()));
    const detail = this.startupErrorOutput ? ` Startup error: ${this.startupErrorOutput}` : "";
    const message = `Mantis backend did not become ready before the startup timeout.${detail}`;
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

  private async waitForRuntimeRecord(runtimeId: string, deadline: number): Promise<RuntimeRecord | undefined> {
    while (Date.now() < deadline) {
      const record = (await this.registry.snapshot()).find((item) => item.runtimeId === runtimeId);
      if (!record) return undefined;
      if (record.url && ["healthy", "degraded", "reconnecting"].includes(record.lifecycleState)) return record;
      await new Promise((resolveWait) => setTimeout(resolveWait, Math.min(250, Math.max(1, deadline - Date.now()))));
    }
    return undefined;
  }

  private async validateRuntime(url: string, expectedRuntimeId: string | undefined, deadline: number, expectedEngine?: AgentExecutionEngine): Promise<boolean> {
    const timeout = Math.min(this.healthRequestTimeoutMs(), Math.max(100, deadline - Date.now()));
    try {
      const response = await fetchWithTimeout(`${url}/api/v1/development/health`, { headers: { Accept: "application/json" } }, timeout);
      if (!response.ok) return false;
      const payload = await response.json() as { application?: string; provider?: string; runtime_instance_id?: string; protocol_version?: string; backend_version?: string; offline_mode?: boolean; agent_execution_engine?: AgentExecutionEngine };
      const validApplication = payload.application === "Mantis";
      const validProtocol = payload.protocol_version === "1";
      const validProvider = !this.offlineMode() || (payload.provider === "mock" && payload.offline_mode === true);
      const validRuntime = !expectedRuntimeId || payload.runtime_instance_id === expectedRuntimeId;
      const validEngine = !expectedEngine || payload.agent_execution_engine === expectedEngine;
      if (expectedRuntimeId && this.runtimeClaim?.record.runtimeId === expectedRuntimeId) {
        await this.registry.update(expectedRuntimeId, { backendVersion: payload.backend_version });
      }
      this.log(`Runtime identity validated: application=${payload.application ?? "unknown"} provider=${payload.provider ?? "unknown"} engine=${payload.agent_execution_engine ?? "unknown"} protocol=${payload.protocol_version ?? "unknown"}.`);
      return validApplication && validProtocol && validProvider && validRuntime && validEngine;
    } catch (error: unknown) {
      this.log(`Runtime identity validation failed: ${safeLog(error instanceof Error ? error.message : String(error))}`);
      return false;
    }
  }

  private startRuntimeTimers(): void {
    this.clearRuntimeTimers();
    if (!this.runtimeClaim || this.mode() !== "managed") return;
    this.heartbeatTimer = setInterval(() => {
      const claim = this.runtimeClaim;
      if (claim) void this.registry.heartbeat(claim.record.runtimeId, claim.leaseId).catch((error: unknown) => this.log(`[runtime heartbeat failed] ${safeLog(String(error))}`));
    }, 10_000);
    this.healthMonitorTimer = setInterval(() => void this.monitorHealth(), 10_000);
  }

  private clearRuntimeTimers(): void {
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    if (this.healthMonitorTimer) clearInterval(this.healthMonitorTimer);
    this.heartbeatTimer = undefined;
    this.healthMonitorTimer = undefined;
  }

  private async monitorHealth(): Promise<void> {
    if (!this.processReady || this.intentionalStop || this.recoveryInProgress || this.mode() !== "managed") return;
    if (await this.isHealthy(this.status.url, this.healthRequestTimeoutMs())) {
      this.consecutiveHealthFailures = 0;
      this.lastHealthyAt = new Date().toISOString();
      if (this.runtimeClaim) await this.registry.update(this.runtimeClaim.record.runtimeId, { lifecycleState: "healthy" });
      return;
    }
    this.consecutiveHealthFailures += 1;
    if (this.consecutiveHealthFailures < 3) {
      this.setStatus({ ...this.status, state: "degraded", lastHealthyAt: this.lastHealthyAt, message: `Backend /health check failed (${this.consecutiveHealthFailures}/3). Reason: ${this.lastHealthFailure ?? "unknown health-check failure"}` });
      return;
    }
    if (this.restartCount >= this.maxRestartAttempts()) {
      this.setStatus({ ...this.status, state: "failed", message: `Automatic recovery limit reached: ${this.lastHealthFailure ?? "health checks failed"}.` });
      return;
    }
    this.recoveryInProgress = true;
    this.restartCount += 1;
    this.setStatus({ ...this.status, state: "recovering", recoveryAttempt: this.restartCount, message: "Backend health degraded; restarting the owned backend." });
    try {
      await this.stop(Math.min(3_000, this.shutdownTimeoutMs()), "automatic recovery after health degradation");
      await this.ensureStarted();
    } catch (error: unknown) {
      this.log(`[automatic recovery failed] ${safeLog(error instanceof Error ? error.message : String(error))}`);
    } finally {
      this.recoveryInProgress = false;
      this.consecutiveHealthFailures = 0;
    }
  }

  private async terminateOwnedRuntime(record: RuntimeRecord, child: ChildProcessWithoutNullStreams | undefined, timeoutMs: number): Promise<void> {
    const pid = record.backendPid;
    if (!pid) return;
    const directlyOwned = Boolean(child && child.pid === pid);
    const verified = directlyOwned || await this.verifyProcessIdentity(record);
    if (!verified) {
      this.log(`Refusing to terminate PID ${pid}: process identity did not match the owned runtime.`);
      return;
    }
    if (child && !child.killed) child.kill();
    if (process.platform === "win32") {
      await new Promise<void>((resolveStop) => {
        execFile("taskkill.exe", ["/PID", String(pid), "/T", "/F"], { windowsHide: true }, () => resolveStop());
      });
    } else {
      try { process.kill(pid, "SIGTERM"); } catch { /* already exited */ }
    }
    const deadline = Date.now() + Math.max(100, timeoutMs);
    while (Date.now() < deadline && this.processAlive(pid)) await new Promise((resolveWait) => setTimeout(resolveWait, 50));
    if (this.processAlive(pid)) this.log(`Owned backend PID ${pid} did not exit before the shutdown deadline.`);
  }

  private async verifyProcessIdentity(record: RuntimeRecord): Promise<boolean> {
    if (!record.backendPid || !this.processAlive(record.backendPid)) return false;
    if (process.platform !== "win32") return true;
    const command = "$p=Get-Process -Id " + String(record.backendPid) + " -ErrorAction Stop; [pscustomobject]@{Path=$p.Path;Start=$p.StartTime.ToUniversalTime().ToString('o')} | ConvertTo-Json -Compress";
    return new Promise<boolean>((resolveIdentity) => {
      execFile("powershell.exe", ["-NoLogo", "-NoProfile", "-Command", command], { windowsHide: true, timeout: 2_000 }, (error, stdout) => {
        if (error) { resolveIdentity(false); return; }
        try {
          const info = JSON.parse(stdout) as { Path?: string; Start?: string };
          const pathMatches = String(info.Path ?? "").toLowerCase() === record.pythonPath.toLowerCase();
          const startMatches = !record.backendStartedAt || Math.abs(Date.parse(info.Start ?? "") - Date.parse(record.backendStartedAt)) < 5_000;
          resolveIdentity(pathMatches && startMatches);
        } catch { resolveIdentity(false); }
      });
    });
  }

  private processAlive(pid: number): boolean {
    try { process.kill(pid, 0); return true; } catch { return false; }
  }

  private async isHealthy(url: string, timeoutMs: number): Promise<boolean> {
    const controller = new AbortController();
    this.log(`Health request started (transport=${transportFor(`${url}/health`)}, timeout=${timeoutMs}ms).`);
    try {
      const response = await fetchWithTimeout(`${url}/health`, { signal: controller.signal }, timeoutMs);
      await response.arrayBuffer().catch(() => undefined);
      this.log(`Health check /health response received: HTTP ${response.status}.`);
      this.lastHealthFailure = response.ok ? undefined : `HTTP ${response.status} from /health`;
      return response.ok;
    } catch (error: unknown) {
      const message = safeLog(error instanceof Error ? error.message : String(error));
      this.lastHealthFailure = `${message} from /health`;
      this.log(`Health check /health failed: ${message}`);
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
  private offlineMode(): boolean {
    // Offline mode is a workspace safety choice. Do not let a global setting
    // from a test window silently turn every other project into MockProvider.
    // A workspace-level true/false value is respected; no workspace override
    // means live provider mode.
    const configuration = vscode.workspace.getConfiguration("mantis.backend");
    // The production VS Code API exposes inspect(), but lightweight Extension
    // Host/test doubles may only implement get(). Keep the compatibility check
    // before invoking inspect so startup never crashes in those environments.
    if (typeof configuration.inspect !== "function") return configuration.get<boolean>("offlineTestMode", false);
    const inspected = configuration.inspect<boolean>("offlineTestMode");
    if (inspected && Object.prototype.hasOwnProperty.call(inspected, "workspaceFolderValue")) {
      return inspected.workspaceFolderValue === true;
    }
    return false;
  }
  private automaticRestart(): boolean { return this.configuration("automaticRestart", true); }
  private maxRestartAttempts(): number { return this.configuration("maxAutomaticRestartAttempts", 3); }
  public startupDeadlineMs(): number { return Math.max(1_000, Number(this.configuration("startupTimeoutSeconds", 60)) * 1_000); }
  private healthPollIntervalMs(): number { return Math.max(100, Number(this.configuration("healthCheckIntervalSeconds", 0.5)) * 1_000); }
  private healthRequestTimeoutMs(): number { return Math.max(100, Number(this.configuration("healthRequestTimeoutMilliseconds", 3_000))); }
  private shutdownTimeoutMs(): number { return Math.max(100, Number(this.configuration("shutdownTimeoutMilliseconds", 3_000))); }
  private configPort(): number { return this.configuration("port", 8001); }
  private configUrl(): string { return String(this.configuration("url", "http://127.0.0.1:8001")).replace(/\/$/, ""); }
  private registryPath(): string {
    const configured = String(process.env.MANTIS_RUNTIME_REGISTRY_PATH ?? "").trim();
    return configured || join(this.context.globalStorageUri.fsPath, "runtime-registry.json");
  }
  private installationDirectory(): string {
    const configured = String(this.configuration("installationDirectory", "")).trim();
    if (configured) return resolve(configured);
    const environmentConfigured = String(process.env.MANTIS_BACKEND_INSTALLATION_DIRECTORY ?? process.env.MANTIS_BACKEND_ROOT ?? "").trim();
    if (environmentConfigured) return resolve(environmentConfigured);

    // A development checkout contains the backend beside the extension. An
    // installed VSIX does not, so never guess from the user's workspace or
    // arbitrary extension-storage parents.
    let candidate = resolve(dirname(this.context.extensionPath));
    for (let depth = 0; depth < 5; depth += 1) {
      if (existsSync(join(candidate, "backend", "main.py"))) return candidate;
      const parent = dirname(candidate);
      if (parent === candidate) break;
      candidate = parent;
    }
    return "";
  }
  private pythonPath(installation: string): string {
    const configured = String(this.configuration("pythonPath", "")).trim();
    return configured ? (isAbsolute(configured) ? configured : resolve(installation, configured)) : join(installation, ".venv", "Scripts", "python.exe");
  }
  private configuration<T>(key: string, fallback: T): T {
    // Only the isolated Extension Host harness may override connection mode;
    // normal users always use VS Code configuration and saved settings.
    if (process.env.MANTIS_EXTENSION_TEST_MODE === "1") {
      if (key === "mode" && process.env.MANTIS_EXTENSION_TEST_BACKEND_MODE) return process.env.MANTIS_EXTENSION_TEST_BACKEND_MODE as T;
      if (key === "url" && process.env.MANTIS_EXTENSION_TEST_BACKEND_URL) return process.env.MANTIS_EXTENSION_TEST_BACKEND_URL as T;
    }
    return vscode.workspace.getConfiguration("mantis.backend").get<T>(key, fallback);
  }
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
