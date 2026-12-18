import * as vscode from "vscode";
import { SessionManager } from "../auth/session";
import { fetchWithTimeout } from "./http";
import { request as nodeRequest } from "node:http";
import type { ChangeSet, ChatResult, Conversation, GitHubAccount, GitHubRepository, GitHubWorkItem, WorkspaceResponse } from "../types";

export interface ModelProfile {
  name: string;
  alias: string;
  model_id: string;
  display_name: string;
  provider: string;
  approved: boolean;
}

export interface BackendHealth {
  status: string;
  application: string;
  agent_id: string;
  model_id: string;
  provider: string;
}

export interface Capabilities {
  model_id: string;
  modes: Record<string, string>;
  provider_health?: Record<string, unknown>;
}

export interface ConnectivityProbe {
  transport: "fetch" | "node:http" | "mantis-client";
  path: string;
  started_at: string;
  duration_ms: number;
  status?: number;
  headers_received: boolean;
  parsed: boolean;
  timeout_stage?: string;
  error?: string;
}

export class MantisClient {
  private readonly session: SessionManager;

  public constructor(private readonly getBaseUrl: () => string, private readonly output: vscode.OutputChannel) {
    this.session = new SessionManager(getBaseUrl, output);
  }

  public resetSession(): void { this.session.reset(); }

  public async health(signal?: AbortSignal): Promise<BackendHealth> {
    return this.request<BackendHealth>("/api/v1/development/health", { signal });
  }

  public async capabilities(signal?: AbortSignal): Promise<Capabilities> {
    return this.request<Capabilities>("/api/v1/development/capabilities", { signal });
  }

  public async connect(signal?: AbortSignal): Promise<{ health: BackendHealth; capabilities: Capabilities }> {
    // capabilities is protected by LocalSessionMiddleware, so this sequence
    // verifies both the public process health and authenticated API access.
    const health = await this.health(signal);
    const capabilities = await this.capabilities(signal);
    return { health, capabilities };
  }

  public async models(signal?: AbortSignal): Promise<{ profiles: ModelProfile[]; provider?: string; live_calls_enabled?: boolean }> {
    return this.request("/api/v1/models", { signal });
  }

  public async openWorkspace(workspacePath: string, trusted: boolean, signal?: AbortSignal): Promise<WorkspaceResponse> {
    return this.request<WorkspaceResponse>("/api/v1/development/workspaces/open", {
      method: "POST",
      body: JSON.stringify({ workspace_path: workspacePath, trusted }),
      signal
    });
  }

  public async indexStatus(workspaceId: string, signal?: AbortSignal): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>(`/api/v1/development/workspaces/${encodeURIComponent(workspaceId)}/index`, { signal });
  }

  public async testBackendConnectivity(): Promise<ConnectivityProbe[]> {
    const probes: ConnectivityProbe[] = [];
    const paths = ["/health", "/api/v1/development/health"];
    let token = "";
    try { token = await this.session.getToken(); } catch { /* public probe still remains useful */ }
    for (const path of paths) {
      probes.push(await this.fetchProbe(path, token));
      probes.push(await this.nodeHttpProbe(path, token));
    }
    const started = Date.now();
    try {
      const health = await this.health();
      probes.push({ transport: "mantis-client", path: "/api/v1/development/health", started_at: new Date(started).toISOString(), duration_ms: Date.now() - started, status: 200, headers_received: true, parsed: Boolean(health.provider) });
    } catch (error: unknown) {
      probes.push({ transport: "mantis-client", path: "/api/v1/development/health", started_at: new Date(started).toISOString(), duration_ms: Date.now() - started, headers_received: false, parsed: false, error: error instanceof Error ? error.message : String(error) });
    }
    return probes;
  }

  public async createConversation(title: string, workspaceId?: string, signal?: AbortSignal): Promise<Conversation> {
    return this.request<Conversation>("/api/v1/development/conversations", {
      method: "POST",
      body: JSON.stringify({ title, workspace_id: workspaceId ?? null }),
      signal
    });
  }

  public async listConversations(workspaceId?: string, signal?: AbortSignal): Promise<Conversation[]> {
    const suffix = workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : "";
    return this.request<Conversation[]>(`/api/v1/development/conversations${suffix}`, { signal });
  }

  public async getConversation(conversationId: string, signal?: AbortSignal): Promise<Conversation> {
    return this.request<Conversation>(`/api/v1/development/conversations/${encodeURIComponent(conversationId)}`, { signal });
  }

  public async chat(payload: {
    task_id: string;
    task: string;
    mode: "ask" | "plan";
    workspace_id?: string;
    conversation_id?: string;
    current_file?: string;
    current_content?: string;
    selection?: string;
    context_refs?: string[];
    prior_messages?: Array<{ role: "user" | "assistant"; content: string }>;
    model_profile?: string;
  }, signal?: AbortSignal): Promise<ChatResult> {
    return this.request<ChatResult>("/api/v1/development/chat", {
      method: "POST",
      body: JSON.stringify(payload),
      signal
    });
  }

  public async spending(signal?: AbortSignal): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>("/api/v1/development/spending", { signal });
  }

  public async listFiles(workspaceId: string): Promise<Array<{ path: string; kind: "file" | "directory"; size: number }>> {
    return this.request<Array<{ path: string; kind: "file" | "directory"; size: number }>>(`/api/v1/development/workspaces/${encodeURIComponent(workspaceId)}/files`);
  }

  public async readFile(workspaceId: string, path: string): Promise<{ path: string; content: string }> {
    return this.request<{ path: string; content: string }>(`/api/v1/development/workspaces/${encodeURIComponent(workspaceId)}/file?path=${encodeURIComponent(path)}`);
  }

  public async proposeEdit(payload: { task_id: string; workspace_id: string; task: string; current_file?: string; current_content?: string; selection?: string; context_refs?: string[]; model_profile?: string }): Promise<ChangeSet> {
    return this.request<ChangeSet>("/api/v1/development/edit/propose", { method: "POST", body: JSON.stringify(payload) });
  }

  public async applyEdit(taskId: string, paths: string[], unsavedPaths: string[]): Promise<ChangeSet> {
    return this.request<ChangeSet>(`/api/v1/development/edit/${encodeURIComponent(taskId)}/apply`, { method: "POST", body: JSON.stringify({ paths, unsaved_paths: unsavedPaths }) });
  }

  public async rejectEdit(taskId: string, paths: string[]): Promise<ChangeSet> {
    return this.request<ChangeSet>(`/api/v1/development/edit/${encodeURIComponent(taskId)}/reject`, { method: "POST", body: JSON.stringify({ paths }) });
  }

  public async undoEdit(taskId: string): Promise<{ status: string; task_id: string }> {
    return this.request(`/api/v1/development/edit/${encodeURIComponent(taskId)}/undo`, { method: "POST", body: "{}" });
  }

  public async githubAccount(): Promise<GitHubAccount> {
    return this.request<GitHubAccount>("/api/v1/github/account");
  }

  public async githubAuthorizationUrl(): Promise<string> {
    const result = await this.request<{ authorization_url: string }>("/api/v1/github/oauth/start");
    return result.authorization_url;
  }

  public async githubRepositories(): Promise<GitHubRepository[]> {
    return this.request<GitHubRepository[]>("/api/v1/github/repositories");
  }

  public async githubIssues(repository: string): Promise<GitHubWorkItem[]> {
    return this.request<GitHubWorkItem[]>(`/api/v1/github/issues?repository=${encodeURIComponent(repository)}&state=open`);
  }

  public async githubPulls(repository: string): Promise<GitHubWorkItem[]> {
    return this.request<GitHubWorkItem[]>(`/api/v1/github/pulls?repository=${encodeURIComponent(repository)}&state=open`);
  }

  public async githubCreateIssue(repository: string, title: string, body: string): Promise<GitHubWorkItem> {
    return this.request<GitHubWorkItem>("/api/v1/github/issues", { method: "POST", body: JSON.stringify({ repository, title, body, confirmed: true }) });
  }

  public async githubCreatePull(repository: string, title: string, body: string, head: string, base: string): Promise<GitHubWorkItem> {
    return this.request<GitHubWorkItem>("/api/v1/github/pulls", { method: "POST", body: JSON.stringify({ repository, title, body, head, base, confirmed: true }) });
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const method = (init.method ?? "GET").toUpperCase();
    const canRefresh = method === "GET" || method === "HEAD";
    return this.requestOnce<T>(path, init).catch(async (error: unknown) => {
      if (canRefresh && error instanceof AuthenticationError) {
        this.session.reset();
        return this.requestOnce<T>(path, init);
      }
      throw error;
    });
  }

  private async requestOnce<T>(path: string, init: RequestInit): Promise<T> {
    try {
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] HTTP request started: ${(init.method ?? "GET").toUpperCase()} ${path}`);
      const token = await this.session.getToken(init.signal ?? undefined);
      const response = await fetchWithTimeout(`${this.getBaseUrl()}${path}`, {
        ...init,
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Development-Token": token, ...(init.headers ?? {}) }
      }, 30_000);
      if (response.status === 401) throw new AuthenticationError("Mantis session expired.");
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] HTTP response received: ${response.status} ${path}`);
      if (!response.ok) {
        const payload = await response.json().catch(() => ({ detail: "Mantis request failed." })) as { detail?: unknown };
        const detail = typeof payload.detail === "string" ? payload.detail : typeof payload.detail === "object" && payload.detail && "message" in payload.detail ? String((payload.detail as { message: unknown }).message) : `Mantis request failed (${response.status}).`;
        throw new Error(detail);
      }
      return await response.json() as T;
    } catch (error: unknown) {
      if (error instanceof DOMException && error.name === "AbortError") throw new Error("Mantis request was cancelled.");
      throw error;
    }
  }

  private async fetchProbe(path: string, token: string): Promise<ConnectivityProbe> {
    const started = Date.now();
    const result: ConnectivityProbe = { transport: "fetch", path, started_at: new Date(started).toISOString(), duration_ms: 0, headers_received: false, parsed: false };
    try {
      const response = await fetchWithTimeout(`${this.getBaseUrl()}${path}`, { headers: token ? { "X-Development-Token": token } : {} }, 3_000);
      result.status = response.status;
      result.headers_received = true;
      await response.json();
      result.parsed = true;
    } catch (error: unknown) {
      result.error = error instanceof Error ? error.message : String(error);
      result.timeout_stage = result.error.toLowerCase().includes("timed out") ? "response" : undefined;
    } finally { result.duration_ms = Date.now() - started; }
    return result;
  }

  private async nodeHttpProbe(path: string, token: string): Promise<ConnectivityProbe> {
    const started = Date.now();
    const result: ConnectivityProbe = { transport: "node:http", path, started_at: new Date(started).toISOString(), duration_ms: 0, headers_received: false, parsed: false };
    await new Promise<void>((resolve) => {
      const target = new URL(`${this.getBaseUrl()}${path}`);
      const request = nodeRequest({ hostname: target.hostname, port: Number(target.port), path: `${target.pathname}${target.search}`, method: "GET", headers: token ? { "X-Development-Token": token } : {}, timeout: 3_000 }, (response) => {
        result.status = response.statusCode;
        result.headers_received = true;
        let body = "";
        response.setEncoding("utf8");
        response.on("data", (chunk) => { if (body.length < 100_000) body += chunk; });
        response.on("end", () => { try { JSON.parse(body); result.parsed = true; } catch { result.parsed = false; } resolve(); });
      });
      request.on("timeout", () => { result.timeout_stage = "response"; request.destroy(new Error("HTTP request timed out after 3000ms.")); });
      request.on("error", (error) => { result.error = error.message; resolve(); });
      request.end();
    });
    result.duration_ms = Date.now() - started;
    return result;
  }
}

export class AuthenticationError extends Error {
  public override readonly name = "AuthenticationError";
}
