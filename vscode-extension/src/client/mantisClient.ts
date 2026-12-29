import * as vscode from "vscode";
import { SessionManager } from "../auth/session";
import { fetchWithTimeout, transportFor } from "./http";
import { request as nodeRequest } from "node:http";
import type { AgentPlan, ChatResult, CommandRecord, Conversation, ExecutionRecord, OptimizationSnapshot, UsageSnapshot, WorkspaceResponse } from "../types";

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
  runtime_instance_id?: string;
  protocol_version?: string;
  backend_version?: string;
  offline_mode?: boolean;
}

export interface Capabilities {
  model_id: string;
  modes: Record<string, string>;
  provider_health?: Record<string, unknown>;
}

export interface IntentDecision {
  intent: "chat" | "question" | "small_edit" | "multi_step_task" | "ambiguous";
  task_kind?: string;
  reason?: string;
  question?: string | null;
  options?: string[];
  control?: string;
  confidence?: number;
  read_only?: boolean;
  requires_context?: boolean;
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

export interface EditProposal {
  change_set_id: string; task_id: string; workspace_id: string; conversation_id?: string | null; instruction: string;
  request_id?: string | null; summary: string; status: string; checkpoint_id?: string | null;
  changes: Array<{ change_id: string; path: string; change_type: "create" | "modify" | "delete"; original_hash?: string | null; proposed_content: string; additions: number; deletions: number; status: string; validation_errors: string[] }>;
}

export interface ContextPreviewItem {
  item_id: string;
  source: string;
  path?: string | null;
  content: string;
  required: boolean;
  selected: boolean;
  token_estimate: number;
  truncated: boolean;
  exclusion_reason?: string | null;
  content_hash: string;
}

export interface ContextPreview {
  request_id: string;
  items: ContextPreviewItem[];
  token_budget: { model_capacity: number; hard_input_limit: number; estimated_input_tokens: number; allocated_input_tokens: number };
  selected_count: number;
}

export interface PromptSuggestion {
  request_id: string;
  original_prompt: string;
  understanding: string;
  suggested_prompt: string;
  changed: boolean;
}

export interface AdditionalContextFile { path: string; content: string; dirty: boolean }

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

  public async getConversation(conversationId: string, workspaceId?: string, signal?: AbortSignal): Promise<Conversation> {
    const suffix = workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : "";
    return this.request<Conversation>(`/api/v1/development/conversations/${encodeURIComponent(conversationId)}${suffix}`, { signal });
  }

  public async appendConversationMessage(conversationId: string, message: { role: "user" | "assistant"; content: string; model?: string; usage?: Record<string, number>; latency_ms?: number }, signal?: AbortSignal): Promise<Conversation> {
    return this.request<Conversation>(`/api/v1/development/conversations/${encodeURIComponent(conversationId)}/messages`, {
      method: "POST",
      body: JSON.stringify(message),
      signal,
    });
  }

  public async renameConversation(conversationId: string, title: string, workspaceId?: string, signal?: AbortSignal): Promise<Conversation> {
    return this.request<Conversation>(`/api/v1/development/conversations/${encodeURIComponent(conversationId)}`, {
      method: "PATCH",
      body: JSON.stringify({ title, workspace_id: workspaceId ?? null }),
      signal,
    });
  }

  public async deleteConversation(conversationId: string, workspaceId?: string, signal?: AbortSignal): Promise<{ status: string; conversation_id: string }> {
    const suffix = workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : "";
    return this.request(`/api/v1/development/conversations/${encodeURIComponent(conversationId)}${suffix}`, { method: "DELETE", signal });
  }


  // public async renameConversation(conversationId: string, title: string, workspaceId?: string, signal?: AbortSignal): Promise<Conversation> {
  //   return this.request<Conversation>(`/api/v1/development/conversations/${encodeURIComponent(conversationId)}`, {
  //     method: "PATCH",
  //     body: JSON.stringify({ title, workspace_id: workspaceId ?? null }),
  //     signal,
  //   });
  // }

  // public async deleteConversation(conversationId: string, workspaceId?: string, signal?: AbortSignal): Promise<{ status: string; conversation_id: string }> {
  //   const suffix = workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : "";
  //   return this.request(`/api/v1/development/conversations/${encodeURIComponent(conversationId)}${suffix}`, {
  //     method: "DELETE",
  //     signal,
  //   });
  // }

  public async clearConversation(conversationId: string, signal?: AbortSignal): Promise<Conversation> {
    return this.request<Conversation>(`/api/v1/development/conversations/${encodeURIComponent(conversationId)}/clear`, {
      method: "POST",
      signal,
    });
  }

  public async chat(payload: {
    task_id: string;
    task: string;
    mode: "auto" | "ask" | "plan";
    workspace_id?: string;
    conversation_id?: string;
    current_file?: string;
    current_content?: string;
    selection?: string;
    context_refs?: string[];
    terminal_output?: string;
    terminal_command?: string;
    terminal_exit_code?: number;
    excluded_context_ids?: string[];
    additional_context?: AdditionalContextFile[];
    context_item_hashes?: Record<string, string>;
    prior_messages?: Array<{ role: "user" | "assistant"; content: string }>;
    model_profile?: string;
  }, signal?: AbortSignal): Promise<ChatResult> {
    return this.request<ChatResult>("/api/v1/development/chat", {
      method: "POST",
      body: JSON.stringify(payload),
      signal
    });
  }

  public async suggestPrompt(payload: { task_id: string; task: string; mode?: "auto" | "ask" | "plan" | "edit" | "agent"; workspace_id?: string; conversation_id?: string; active_language?: string; active_file?: string; selection?: string; model_profile?: string }, signal?: AbortSignal): Promise<PromptSuggestion> {
    return this.request<PromptSuggestion>("/api/v1/development/chat/prompt-suggestion", {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    });
  }

  public async previewContext(payload: {
    task_id: string; task: string; mode: "auto" | "ask" | "plan";
    workspace_id?: string; conversation_id?: string; current_file?: string; current_content?: string;
    selection?: string; context_refs?: string[]; terminal_output?: string; terminal_command?: string;
    terminal_exit_code?: number; additional_context?: AdditionalContextFile[];
    prior_messages?: Array<{ role: "user" | "assistant"; content: string }>; model_profile?: string;
  }, signal?: AbortSignal): Promise<ContextPreview> {
    return this.request<ContextPreview>("/api/v1/development/chat/context-preview", {
      method: "POST", body: JSON.stringify(payload), signal,
    });
  }

  public async classifyIntent(payload: {
    task: string;
    workspace_id?: string;
    conversation_id?: string;
    prior_messages?: Array<{ role: "user" | "assistant"; content: string }>;
    model_profile?: string;
  }, signal?: AbortSignal): Promise<IntentDecision> {
    return this.request<IntentDecision>("/api/v1/development/intent", {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    });
  }

  public async createPlan(payload: {
    task_id: string; request: string; workspace_id?: string; conversation_id?: string; model_profile?: string;
    current_file?: string; current_content?: string; selection?: string; context_refs?: string[];
    terminal_output?: string; terminal_command?: string; terminal_exit_code?: number;
    excluded_context_ids?: string[]; additional_context?: AdditionalContextFile[];
    prior_messages?: Array<{ role: "user" | "assistant"; content: string }>;
  }, signal?: AbortSignal): Promise<AgentPlan> {
    return this.request<AgentPlan>("/api/v1/development/planning", { method: "POST", body: JSON.stringify(payload), signal });
  }

  public async listPlans(workspaceId?: string, conversationId?: string, signal?: AbortSignal): Promise<AgentPlan[]> {
    const params = new URLSearchParams();
    if (workspaceId) params.set("workspace_id", workspaceId);
    if (conversationId) params.set("conversation_id", conversationId);
    const suffix = params.size ? `?${params.toString()}` : "";
    return this.request<AgentPlan[]>(`/api/v1/development/planning${suffix}`, { signal });
  }

  public async modifyPlan(plan: AgentPlan, payload: { operation: "modify" | "add_step" | "remove_step" | "update_step" | "reorder"; instruction?: string; step_id?: string; title?: string; description?: string; order?: number }): Promise<AgentPlan> {
    return this.request<AgentPlan>(`/api/v1/development/planning/${encodeURIComponent(plan.plan_id)}/modify`, { method: "POST", body: JSON.stringify({ ...payload, expected_revision: plan.revision, workspace_id: plan.workspace_id ?? null, conversation_id: plan.conversation_id ?? null }) });
  }

  public async decidePlan(plan: AgentPlan, action: "approve" | "reject" | "cancel"): Promise<AgentPlan> {
    return this.request<AgentPlan>(`/api/v1/development/planning/${encodeURIComponent(plan.plan_id)}/${action}`, { method: "POST", body: JSON.stringify({ revision: plan.revision, content_hash: plan.content_hash, workspace_id: plan.workspace_id ?? null, conversation_id: plan.conversation_id ?? null }) });
  }

  public async executePlan(plan: AgentPlan): Promise<ExecutionRecord> {
    return this.request<ExecutionRecord>(`/api/v1/development/planning/${encodeURIComponent(plan.plan_id)}/execute`, {
      method: "POST",
      body: JSON.stringify({ workspace_id: plan.workspace_id ?? null, conversation_id: plan.conversation_id ?? null, revision: plan.revision, content_hash: plan.content_hash })
    });
  }

  public async listExecutions(workspaceId: string, conversationId?: string, signal?: AbortSignal): Promise<ExecutionRecord[]> {
    const params = new URLSearchParams({ workspace_id: workspaceId });
    if (conversationId) params.set("conversation_id", conversationId);
    return this.request<ExecutionRecord[]>(`/api/v1/development/executions?${params.toString()}`, { signal });
  }

  public async getExecution(executionId: string, workspaceId: string, conversationId?: string, signal?: AbortSignal): Promise<ExecutionRecord> {
    const params = new URLSearchParams({ workspace_id: workspaceId });
    if (conversationId) params.set("conversation_id", conversationId);
    return this.request<ExecutionRecord>(`/api/v1/development/executions/${encodeURIComponent(executionId)}?${params.toString()}`, { signal });
  }

  public async controlExecution(executionId: string, action: "pause" | "resume" | "cancel", workspaceId: string, conversationId?: string): Promise<ExecutionRecord> {
    return this.request<ExecutionRecord>(`/api/v1/development/executions/${encodeURIComponent(executionId)}/${action}`, {
      method: "POST", body: JSON.stringify({ workspace_id: workspaceId, conversation_id: conversationId ?? null })
    });
  }

  public async retryExecution(executionId: string, workspaceId: string, conversationId?: string, stepId?: string): Promise<ExecutionRecord> {
    return this.request<ExecutionRecord>(`/api/v1/development/executions/${encodeURIComponent(executionId)}/retry`, {
      method: "POST", body: JSON.stringify({ workspace_id: workspaceId, conversation_id: conversationId ?? null, step_id: stepId ?? null })
    });
  }

  public async requestCommand(executionId: string, payload: { workspace_id: string; conversation_id?: string; step_id: string; tool_id: string; arguments?: Record<string, unknown> }): Promise<CommandRecord> {
    return this.request<CommandRecord>(`/api/v1/development/executions/${encodeURIComponent(executionId)}/commands/request`, { method: "POST", body: JSON.stringify(payload) });
  }

  public async listExecutionCommands(executionId: string, workspaceId: string, conversationId?: string): Promise<CommandRecord[]> {
    const params = new URLSearchParams({ workspace_id: workspaceId });
    if (conversationId) params.set("conversation_id", conversationId);
    return this.request<CommandRecord[]>(`/api/v1/development/executions/${encodeURIComponent(executionId)}/commands?${params.toString()}`);
  }

  public async commandDecision(commandId: string, action: "approve" | "reject" | "cancel" | "retry", payload: { workspace_id: string; conversation_id?: string; payload_hash: string; confirm_high_risk?: boolean }): Promise<CommandRecord> {
    return this.request<CommandRecord>(`/api/v1/development/commands/${encodeURIComponent(commandId)}/${action}`, { method: "POST", body: JSON.stringify(payload) });
  }

  public async proposeEdit(payload: {
    task_id: string; workspace_id: string; conversation_id?: string; task: string; current_file?: string;
    current_content?: string; selection?: string; selection_start_line?: number; selection_end_line?: number;
    document_version?: number; language_id?: string; allow_broader_changes?: boolean; model_profile?: string;
    context_refs?: string[]; excluded_context_ids?: string[]; additional_context?: AdditionalContextFile[];
  }, signal?: AbortSignal): Promise<EditProposal> {
    return this.request<EditProposal>("/api/v1/development/edit/propose", { method: "POST", body: JSON.stringify(payload), signal });
  }

  public async decideEdit(taskId: string, action: "apply" | "reject" | "cancel" | "undo", proposal: EditProposal, paths?: string[], unsavedPaths?: string[]): Promise<EditProposal | { status: string; task_id: string }> {
    return this.request(`/api/v1/development/edit/${encodeURIComponent(taskId)}/${action}`, {
      method: "POST", body: JSON.stringify({ paths: paths ?? [], unsaved_paths: unsavedPaths ?? [], proposal_id: proposal.change_set_id, workspace_id: proposal.workspace_id, conversation_id: proposal.conversation_id })
    });
  }

  public async getEditProposal(taskId: string, workspaceId: string, signal?: AbortSignal): Promise<EditProposal> {
    return this.request<EditProposal>(`/api/v1/development/edit/${encodeURIComponent(taskId)}?workspace_id=${encodeURIComponent(workspaceId)}`, { signal });
  }

  public async getEditPreview(taskId: string, path: string, proposal: EditProposal, signal?: AbortSignal): Promise<{ path: string; original_content: string; proposed_content: string; operation: "create" | "modify" | "delete" }> {
    const params = new URLSearchParams({ workspace_id: proposal.workspace_id, conversation_id: proposal.conversation_id ?? "", proposal_id: proposal.change_set_id });
    return this.request(`/api/v1/development/edit/${encodeURIComponent(taskId)}/preview/${path.split("/").map(encodeURIComponent).join("/")}?${params.toString()}`, { signal });
  }

  public async listEditProposals(workspaceId: string, conversationId?: string, signal?: AbortSignal): Promise<EditProposal[]> {
    const params = new URLSearchParams({ workspace_id: workspaceId });
    if (conversationId) params.set("conversation_id", conversationId);
    return this.request<EditProposal[]>(`/api/v1/development/edit?${params.toString()}`, { signal });
  }

  public async proposeAutonomousTests(workspaceId: string, payload: { changed_paths: string[]; model_profile?: string; conversation_id?: string; requirement?: string }, signal?: AbortSignal): Promise<{ workflow_id: string | null; framework: string; status: string; message?: string; test_cases: unknown[]; proposal?: EditProposal }> {
    return this.request(`/api/v1/development/workspaces/${encodeURIComponent(workspaceId)}/tests/autonomous/propose`, {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    });
  }

  public async runAutonomousTests(workflowId: string, signal?: AbortSignal): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/development/tests/autonomous/${encodeURIComponent(workflowId)}/run`, {
      method: "POST",
      body: "{}",
      signal,
    });
  }

  public async runWorkspaceTests(workspaceId: string, signal?: AbortSignal): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/development/workspaces/${encodeURIComponent(workspaceId)}/tests/run`, {
      method: "POST", body: JSON.stringify({}), signal,
    });
  }

  public async proposeAutonomousCorrection(workflowId: string, payload: { model_profile?: string }, signal?: AbortSignal): Promise<{ workflow_id: string; status: string; proposal?: EditProposal; analysis?: Record<string, unknown>; message?: string }> {
    return this.request(`/api/v1/development/tests/autonomous/${encodeURIComponent(workflowId)}/correction`, {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    });
  }

  public async spending(signal?: AbortSignal): Promise<UsageSnapshot> {
    return this.request<UsageSnapshot>("/api/v1/development/spending", { signal });
  }

  public async optimizationMetrics(workspaceId?: string, sessionId?: string, signal?: AbortSignal): Promise<OptimizationSnapshot> {
    const params = new URLSearchParams();
    if (workspaceId) params.set("workspace_id", workspaceId);
    if (sessionId) params.set("session_id", sessionId);
    const suffix = params.size ? `?${params.toString()}` : "";
    return this.request<OptimizationSnapshot>(`/api/v1/development/optimization-metrics${suffix}`, { signal });
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    return this.requestOnce<T>(path, init).catch(async (error: unknown) => {
      // LocalSessionMiddleware rejects an invalid token before the endpoint
      // handler runs, so retrying once is safe for POST chat/edit/plan calls
      // after a managed backend restart as well as for GET requests.
      if (error instanceof AuthenticationError) {
        this.session.reset();
        return this.requestOnce<T>(path, init);
      }
      throw error;
    });
  }

  private async requestOnce<T>(path: string, init: RequestInit): Promise<T> {
    try {
      const target = `${this.getBaseUrl()}${path}`;
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] HTTP request started: ${(init.method ?? "GET").toUpperCase()} ${path} transport=${transportFor(target)}`);
      const token = await this.session.getToken(init.signal ?? undefined);
      const response = await fetchWithTimeout(target, {
        ...init,
        headers: { Accept: "application/json", "Content-Type": "application/json", "X-Development-Token": token, ...(init.headers ?? {}) }
      }, 30_000);
      if (response.status === 401) throw new AuthenticationError("Mantis session expired.");
      this.output.appendLine(`[Mantis ${new Date().toISOString()}] HTTP response received: ${response.status} ${path}`);
      if (!response.ok) {
        const payload = await response.json().catch(() => ({ detail: "Mantis request failed." })) as { detail?: unknown };
        const value = payload.detail;
        const record = value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
        const nested = record?.error && typeof record.error === "object" && !Array.isArray(record.error) ? record.error as Record<string, unknown> : undefined;
        const detail = typeof value === "string" ? value
          : [record?.message, record?.error, record?.reason, nested?.message, nested?.code].find((item) => typeof item === "string" && item.trim()) as string | undefined
            ?? (value ? JSON.stringify(value).slice(0, 600) : `Mantis request failed (${response.status}).`);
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
      const response = await fetchWithTimeout(`${this.getBaseUrl()}${path}`, { headers: token ? { "X-Development-Token": token } : {} }, 3_000, "fetch");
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
