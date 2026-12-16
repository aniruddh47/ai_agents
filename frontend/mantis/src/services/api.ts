import type { AgentTask, ChangeSet, CodeIndexStatus, CodeSymbol, Conversation, DependencyManifest, FileContent, FilePreview, GitCommit, GitStatus, HistoryRecord, MemoryProposal, MemoryState, ProjectTemplate, SearchResult, TodoItem, WorkspaceFile } from "../types/models";

// Vite proxies relative calls in development. The absolute default is used
// when Electron loads the production bundle from a file:// origin.
const API_ROOT = import.meta.env.DEV
  ? "/api/v1"
  : (import.meta.env.VITE_API_BASE_URL ?? (window.location.protocol === "file:"
    ? "http://127.0.0.1:8001/api/v1"
    : "/api/v1"));

let sessionToken: string | null = null;
let sessionPromise: Promise<string> | null = null;
const MODEL_HEALTH_CACHE_KEY = "mantis-model-health";
let modelHealthPromise: Promise<ModelHealth> | null = null;

export type ModelHealth = {
  status: "ok" | "error" | "disabled" | "unknown";
  cause?: string;
  latencyMs?: number;
  live_calls_enabled?: boolean;
  credentials_configured?: boolean;
};

export type UsageRequest = {
  request_id: string;
  model_id: string;
  status: "pending" | "succeeded" | "failed";
  started_at: string;
  finished_at?: string | null;
  attempt: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cache_read_input_tokens: number;
  cache_creation_input_tokens: number;
  cost_usd: string;
  latency_ms?: number | null;
  error?: string | null;
};

export type UsageDashboard = {
  authorized: boolean;
  live_calls_enabled: boolean;
  credentials_configured: boolean;
  connection_status: "configured" | "disabled";
  active_model_profile?: string;
  session_cost_usd: string;
  daily_cost_usd: string;
  total_cost_usd: string;
  limits_usd: { request: string; session: string; daily: string; total: string };
  purchased_credit_reference_usd: string;
  estimated_remaining_purchased_credits_usd: string;
  remaining_demo_budget_usd: string;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cache_read_input_tokens: number;
  cache_creation_input_tokens: number;
  average_latency_ms: number;
  model_usage: Array<Record<string, string | number>>;
  request_history: UsageRequest[];
  daily_usage: Array<{ day: string; requests: number; total_tokens: number; cost_usd: string }>;
};

export type ModelProfileInfo = {
  name: string;
  alias?: string;
  model_id: string;
  provider: string;
  display_name?: string;
  family?: string | null;
  purpose: string;
  context_capacity?: number;
  max_output_tokens?: number;
  supports_streaming?: boolean;
  supports_tools?: boolean;
  supports_vision?: boolean;
  supports_json?: boolean;
  supports_reasoning?: boolean;
  pricing?: { input_per_mtok: string; output_per_mtok: string; cache_creation_per_mtok: string; cache_read_per_mtok: string };
  approved: boolean;
};

export async function getSessionToken(): Promise<string> {
  if (sessionToken) return sessionToken;
  sessionPromise ??= (window.mantis?.sessionToken?.() ?? Promise.resolve(null))
    .then((electronToken) => electronToken || fetch(`${API_ROOT}/session`, { headers: { "Content-Type": "application/json" } })
      .then(async (response) => {
        if (!response.ok) throw new Error("Mantis session authentication could not be established.");
        const payload = await response.json() as { token?: string };
        if (!payload.token) throw new Error("Mantis session token was not provided.");
        return payload.token;
      }))
    .then((token) => { sessionToken = token; return token; })
    .finally(() => { sessionPromise = null; });
  return sessionPromise;
}

export async function websocketProtocols(): Promise<string[]> {
  return [await getSessionToken()];
}

export function getCachedSessionToken(): string | null {
  return sessionToken;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = await getSessionToken();
  const response = await fetch(`${API_ROOT}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", "X-Development-Token": token, ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({ detail: "Request failed" }));
    throw new Error(typeof payload.detail === "string" ? payload.detail : payload.detail?.message ?? "Request failed");
  }
  const payload = await response.json() as T;
  if (path.startsWith("/models/test") || path.startsWith("/development/chat") || path.startsWith("/development/edit") || path.startsWith("/development/agent")) {
    window.dispatchEvent(new CustomEvent("mantis:usage-updated"));
  }
  return payload;
}

export async function streamAgentEvents(taskId: string, onEvent: (event: AgentTask) => void, signal?: AbortSignal): Promise<void> {
  const token = await getSessionToken();
  const response = await fetch(`${API_ROOT}/development/agent/${taskId}/events`, {
    headers: { Accept: "text/event-stream", "X-Development-Token": token },
    signal,
  });
  if (!response.ok) throw new Error(`Agent event stream failed (${response.status})`);
  if (!response.body) throw new Error("Agent event stream is unavailable");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done });
      const records = buffer.split("\n\n");
      buffer = records.pop() ?? "";
      for (const record of records) {
        const line = record.split("\n").find((item) => item.startsWith("data:"));
        if (line) onEvent(JSON.parse(line.slice(5).trim()) as AgentTask);
      }
      if (done) break;
    }
  } finally {
    reader.releaseLock();
    window.dispatchEvent(new CustomEvent("mantis:usage-updated"));
  }
}

export const api = {
  health: () => request<{ status: string; application: string; agent_id: string; model_id: string; provider?: string }>("/development/health"),
  testModel: (prompt = "Reply with exactly READY.") => request<{ status: string; model_used: string; content: string; latency_ms: number }>("/models/test", {
    method: "POST",
    body: JSON.stringify({ profile: "sonnet", prompt }),
  }),
  modelHealth: (force = false) => request<ModelHealth>(`/development/model-health?force=${force ? "true" : "false"}`),
  models: () => request<{ profiles: ModelProfileInfo[]; provider?: string; live_calls_enabled?: boolean; routing_mode?: string; spending?: Record<string, unknown> }>("/models"),
  spending: () => request<UsageDashboard>("/development/spending"),
  openWorkspace: (workspacePath: string, includeExcluded = false, trusted = false) =>
    request<{ workspace_id: string; name: string; workspace_path: string; files: WorkspaceFile[] }>("/development/workspaces/open", {
      method: "POST",
      body: JSON.stringify({ workspace_path: workspacePath, include_excluded: includeExcluded, trusted }),
    }),
  workspaceRoots: () => request<{ roots: string[]; policy_configured: boolean }>("/development/workspaces/roots"),
  codeIndexStatus: (workspaceId: string) => request<CodeIndexStatus>("/development/workspaces/" + workspaceId + "/index"),
  refreshCodeIndex: (workspaceId: string) => request<CodeIndexStatus>("/development/workspaces/" + workspaceId + "/index/refresh", { method: "POST", body: JSON.stringify({}) }),
  codeSymbols: (workspaceId: string, query = "", limit = 100) => request<CodeSymbol[]>("/development/workspaces/" + workspaceId + "/index/symbols?query=" + encodeURIComponent(query) + "&limit=" + limit),
  templates: () => request<ProjectTemplate[]>("/development/templates"),
  createTemplate: (workspaceId: string, templateId: string, targetPath: string) => request<{ template_id: string; target_path: string; files: string[] }>(`/development/workspaces/${workspaceId}/templates/create`, { method: "POST", body: JSON.stringify({ template_id: templateId, target_path: targetPath }) }),
  dependencies: (workspaceId: string) => request<DependencyManifest[]>(`/development/workspaces/${workspaceId}/dependencies`),
  todos: (workspaceId: string) => request<TodoItem[]>(`/development/workspaces/${workspaceId}/todos`),
  history: (workspaceId: string, path?: string) => request<HistoryRecord[]>(`/development/workspaces/${workspaceId}/history${path ? `?path=${encodeURIComponent(path)}` : ""}`),
  recordHistory: (workspaceId: string, path: string, content: string) => request<HistoryRecord>(`/development/workspaces/${workspaceId}/history`, { method: "POST", body: JSON.stringify({ path, content }) }),
  restoreHistory: (workspaceId: string, versionId: string) => request<HistoryRecord>(`/development/workspaces/${workspaceId}/history/${versionId}/restore`, { method: "POST", body: JSON.stringify({}) }),
  diagnostics: () => request<Array<{ created_at: string; level: string; message: string }>>("/development/diagnostics"),
  memory: (workspaceId: string) => request<MemoryState>("/development/workspaces/" + workspaceId + "/memory"),
  proposeMemory: (workspaceId: string, payload: { action: "add" | "update" | "remove"; fact: string; reason: string; existing_fact?: string }) => request<MemoryProposal>("/development/workspaces/" + workspaceId + "/memory/proposals", { method: "POST", body: JSON.stringify(payload) }),
  approveMemory: (workspaceId: string, proposalId: string) => request<MemoryProposal>("/development/workspaces/" + workspaceId + "/memory/proposals/" + proposalId + "/approve", { method: "POST", body: JSON.stringify({}) }),
  rejectMemory: (workspaceId: string, proposalId: string) => request<MemoryProposal>("/development/workspaces/" + workspaceId + "/memory/proposals/" + proposalId + "/reject", { method: "POST", body: JSON.stringify({}) }),
  listFiles: (workspaceId: string, includeExcluded = false) => request<WorkspaceFile[]>(`/development/workspaces/${workspaceId}/files?include_excluded=${includeExcluded}`),
  readFile: (workspaceId: string, filePath: string) =>
    request<FileContent>(`/development/workspaces/${workspaceId}/file?path=${encodeURIComponent(filePath)}`),
  previewFile: (workspaceId: string, filePath: string) =>
    request<FilePreview>(`/development/workspaces/${workspaceId}/preview?path=${encodeURIComponent(filePath)}`),
  saveFile: (workspaceId: string, filePath: string, content: string) =>
    request<FileContent>(`/development/workspaces/${workspaceId}/file`, {
      method: "POST",
      body: JSON.stringify({ path: filePath, content }),
    }),
  createFile: (workspaceId: string, filePath: string, content = "") =>
    request<FileContent>(`/development/workspaces/${workspaceId}/file/create`, {
      method: "POST",
      body: JSON.stringify({ path: filePath, content }),
    }),
  createFolder: (workspaceId: string, filePath: string) =>
    request<{ status: string; path: string }>(`/development/workspaces/${workspaceId}/folder/create`, {
      method: "POST",
      body: JSON.stringify({ path: filePath }),
    }),
  renamePath: (workspaceId: string, source: string, destination: string) =>
    request<{ status: string; path: string }>(`/development/workspaces/${workspaceId}/rename`, {
      method: "POST",
      body: JSON.stringify({ source, destination }),
    }),
  deletePath: (workspaceId: string, filePath: string) =>
    request<{ status: string; path: string }>(`/development/workspaces/${workspaceId}/delete`, {
      method: "POST",
      body: JSON.stringify({ path: filePath }),
    }),
  copyPath: (workspaceId: string, source: string, destination: string) =>
    request<{ status: string; path: string }>(`/development/workspaces/${workspaceId}/copy`, {
      method: "POST",
      body: JSON.stringify({ source, destination }),
    }),
  movePath: (workspaceId: string, source: string, destination: string) =>
    request<{ status: string; path: string }>(`/development/workspaces/${workspaceId}/move`, {
      method: "POST",
      body: JSON.stringify({ source, destination }),
    }),
  search: (workspaceId: string, query: string, options: { path?: string; caseSensitive?: boolean; useRegex?: boolean; wholeWord?: boolean; includeGlobs?: string[]; excludeGlobs?: string[] } = {}) =>
    request<SearchResult[]>(`/development/workspaces/${workspaceId}/search`, {
      method: "POST",
      body: JSON.stringify({ query, path: options.path ?? "", case_sensitive: options.caseSensitive ?? false, use_regex: options.useRegex ?? false, whole_word: options.wholeWord ?? false, include_globs: options.includeGlobs ?? [], exclude_globs: options.excludeGlobs ?? [], max_results: 100 }),
    }),
  replaceSearch: (workspaceId: string, payload: { query: string; replacement: string; path?: string; paths?: string[]; caseSensitive?: boolean; useRegex?: boolean; wholeWord?: boolean; includeGlobs?: string[]; excludeGlobs?: string[] }) =>
    request<{ files: Array<{ path: string; replacements: number }>; total_replacements: number; checkpoint_id: string | null }>(`/development/workspaces/${workspaceId}/search/replace`, { method: "POST", body: JSON.stringify({ query: payload.query, replacement: payload.replacement, path: payload.path ?? "", paths: payload.paths ?? [], case_sensitive: payload.caseSensitive ?? false, use_regex: payload.useRegex ?? false, whole_word: payload.wholeWord ?? false, include_globs: payload.includeGlobs ?? [], exclude_globs: payload.excludeGlobs ?? [] }) }),
  runCode: (workspaceId: string, filePath: string, content: string) =>
    request<{
      status: "success" | "error" | "timeout";
      language: string;
      exit_code: number | null;
      output: string;
      duration_ms: number;
    }>(`/development/workspaces/${workspaceId}/run`, {
      method: "POST",
      body: JSON.stringify({ path: filePath, content }),
    }),
  listTasks: (workspaceId: string) => request<Array<{ label: string; command: string[]; source: string; problem_matcher?: string | null; detail?: string }>>(`/development/workspaces/${workspaceId}/tasks`),
  gitStatus: (workspaceId: string) => request<GitStatus>(`/development/workspaces/${workspaceId}/git/status`),
  gitDiff: (workspaceId: string, filePath?: string, scope: "working" | "staged" | "head" = "working") => request<{ diff: string }>(`/development/workspaces/${workspaceId}/git/diff?scope=${scope}${filePath ? `&path=${encodeURIComponent(filePath)}` : ""}`),
  gitStage: (workspaceId: string, paths: string[]) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/stage`, { method: "POST", body: JSON.stringify({ paths }) }),
  gitUnstage: (workspaceId: string, paths: string[]) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/unstage`, { method: "POST", body: JSON.stringify({ paths }) }),
  gitStageAll: (workspaceId: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/stage-all`, { method: "POST" }),
  gitUnstageAll: (workspaceId: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/unstage-all`, { method: "POST" }),
  gitDiscard: (workspaceId: string, paths: string[]) => request<{ output: string; checkpoint_id: string | null }>(`/development/workspaces/${workspaceId}/git/discard`, { method: "POST", body: JSON.stringify({ paths }) }),
  gitCommit: (workspaceId: string, message: string, amend = false, signoff = false) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/commit`, { method: "POST", body: JSON.stringify({ message, amend, signoff }) }),
  gitInit: (workspaceId: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/init`, { method: "POST" }),
  gitBranches: (workspaceId: string) => request<{ current: string | null; branches: Array<{ name: string; current: boolean }> }>(`/development/workspaces/${workspaceId}/git/branches`),
  gitCreateBranch: (workspaceId: string, name: string, checkout = true) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/branch/create`, { method: "POST", body: JSON.stringify({ name, checkout }) }),
  gitCheckout: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/branch/checkout`, { method: "POST", body: JSON.stringify({ name }) }),
  gitDeleteBranch: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/branch/delete`, { method: "POST", body: JSON.stringify({ name }) }),
  gitMerge: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/merge`, { method: "POST", body: JSON.stringify({ name }) }),
  gitRebase: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/rebase`, { method: "POST", body: JSON.stringify({ name }) }),
  gitStash: (workspaceId: string, action: "list" | "push" | "apply" | "pop" | "drop", name?: string) => request<Array<{ ref: string; message: string }> | { output: string }>(`/development/workspaces/${workspaceId}/git/stash`, { method: "POST", body: JSON.stringify({ action, name }) }),
  gitRemote: (workspaceId: string, action: "fetch" | "pull" | "push", remote = "origin", branch?: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/remote`, { method: "POST", body: JSON.stringify({ action, remote, branch }) }),
  gitShowCommit: (workspaceId: string, commit: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/commit/${encodeURIComponent(commit)}`),
  gitBlame: (workspaceId: string, filePath: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/blame?path=${encodeURIComponent(filePath)}`),
  gitHistory: (workspaceId: string) => request<GitCommit[]>(`/development/workspaces/${workspaceId}/git/history`),
  proposeEdit: (payload: { task_id: string; workspace_id: string; task: string; current_file?: string; current_content?: string; selection?: string; context_refs?: string[] }) => request<ChangeSet>("/development/edit/propose", { method: "POST", body: JSON.stringify(payload) }),
  applyEdit: (taskId: string, paths: string[] = [], unsavedPaths: string[] = []) => request<ChangeSet>(`/development/edit/${taskId}/apply`, { method: "POST", body: JSON.stringify({ paths, unsaved_paths: unsavedPaths }) }),
  rejectEdit: (taskId: string, paths: string[] = []) => request<ChangeSet>(`/development/edit/${taskId}/reject`, { method: "POST", body: JSON.stringify({ paths }) }),
  undoEdit: (taskId: string) => request<{ status: string; task_id: string }>(`/development/edit/${taskId}/undo`, { method: "POST", body: JSON.stringify({}) }),
  startAgent: (payload: { task_id: string; workspace_id: string; task: string; conversation_id?: string; current_file?: string; current_content?: string; selection?: string; context_refs?: string[]; prior_messages?: Array<{ role: "user" | "assistant"; content: string }>; model_profile?: string; intake?: { allowed_scope?: string[]; base_branch?: string; acceptance_criteria?: string[]; repro_steps?: string[]; logs?: string } }) => request<AgentTask>("/development/agent/start", { method: "POST", body: JSON.stringify(payload) }),
  listAgentTasks: (workspaceId?: string, conversationId?: string) => request<AgentTask[]>(`/development/agent/history${workspaceId || conversationId ? `?${workspaceId ? `workspace_id=${encodeURIComponent(workspaceId)}` : ""}${workspaceId && conversationId ? "&" : ""}${conversationId ? `conversation_id=${encodeURIComponent(conversationId)}` : ""}` : ""}`),
  listAgentRuns: (workspaceId?: string, conversationId?: string) => request<AgentTask[]>(`/development/agent/runs${workspaceId || conversationId ? `?${workspaceId ? `workspace_id=${encodeURIComponent(workspaceId)}` : ""}${workspaceId && conversationId ? "&" : ""}${conversationId ? `conversation_id=${encodeURIComponent(conversationId)}` : ""}` : ""}`),
  getAgentRun: (runId: string) => request<AgentTask>(`/development/agent/runs/${runId}`),
  pauseAgentRun: (runId: string) => request<AgentTask>(`/development/agent/runs/${runId}/pause`, { method: "POST", body: JSON.stringify({}) }),
  resumeAgentRun: (runId: string) => request<AgentTask>(`/development/agent/runs/${runId}/resume`, { method: "POST", body: JSON.stringify({}) }),
  cancelAgentRun: (runId: string) => request<AgentTask>(`/development/agent/runs/${runId}/cancel`, { method: "POST", body: JSON.stringify({}) }),
  getAgent: (taskId: string) => request<AgentTask>(`/development/agent/${taskId}`),
  approveAgentPlan: (taskId: string) => request<AgentTask>(`/development/agent/${taskId}/plan/approve`, { method: "POST", body: JSON.stringify({}) }),
  answerAgent: (taskId: string, answer: string) => request<AgentTask>(`/development/agent/${taskId}/answer`, { method: "POST", body: JSON.stringify({ answer }) }),
  approveAgent: (taskId: string, paths: string[] = [], contentByPath: Record<string, string> = {}, unsavedPaths: string[] = []) => request<AgentTask>(`/development/agent/${taskId}/approve`, { method: "POST", body: JSON.stringify({ paths, content_by_path: contentByPath, unsaved_paths: unsavedPaths }) }),
  rejectAgent: (taskId: string, paths: string[] = []) => request<AgentTask>(`/development/agent/${taskId}/reject`, { method: "POST", body: JSON.stringify({ paths }) }),
  undoAgent: (taskId: string) => request<AgentTask>(`/development/agent/${taskId}/undo`, { method: "POST", body: JSON.stringify({}) }),
  approveAgentCommand: (taskId: string) => request<AgentTask>(`/development/agent/${taskId}/command/approve`, { method: "POST", body: JSON.stringify({}) }),
  rejectAgentCommand: (taskId: string) => request<AgentTask>(`/development/agent/${taskId}/command/reject`, { method: "POST", body: JSON.stringify({}) }),
  agentEventsUrl: (taskId: string) => `${API_ROOT}/development/agent/${taskId}/events`,
  streamAgentEvents,
  cancelAgent: (taskId: string) => request<AgentTask>(`/development/agent/${taskId}/cancel`, { method: "POST", body: JSON.stringify({}) }),
  verifyAgent: (taskId: string, command: string[], timeoutSeconds = 60) => request<AgentTask>(`/development/agent/${taskId}/verify`, { method: "POST", body: JSON.stringify({ command, timeout_seconds: timeoutSeconds }) }),
  retryDebug: (taskId: string) => request<AgentTask>(`/development/agent/${taskId}/debug/retry`, { method: "POST", body: JSON.stringify({}) }),
  listConversations: (workspaceId?: string) => request<Conversation[]>(`/development/conversations${workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : ""}`),
  createConversation: (title = "New conversation", workspaceId?: string) => request<Conversation>("/development/conversations", { method: "POST", body: JSON.stringify({ title, workspace_id: workspaceId ?? null }) }),
  getConversation: (conversationId: string) => request<Conversation>(`/development/conversations/${conversationId}`),
  renameConversation: (conversationId: string, title: string) => request<Conversation>(`/development/conversations/${conversationId}`, { method: "PATCH", body: JSON.stringify({ title }) }),
  deleteConversation: (conversationId: string) => request<{ status: string; conversation_id: string }>(`/development/conversations/${conversationId}`, { method: "DELETE" }),
  clearConversation: (conversationId: string) => request<Conversation>(`/development/conversations/${conversationId}/clear`, { method: "POST" }),
  appendConversationMessage: (conversationId: string, message: { role: "user" | "assistant"; content: string; model?: string; usage?: Record<string, number>; latency_ms?: number }) => request<Conversation>(`/development/conversations/${conversationId}/messages`, { method: "POST", body: JSON.stringify(message) }),
  chat: (payload: {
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
  }) =>
    request<{
      task_id: string;
      mode: "ask" | "plan";
      answer: string;
      model_used: string;
      context_files: string[];
      usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
      latency_ms: number;
    metadata?: { intent?: string; options?: string[]; permission?: string; memory_proposals?: MemoryProposal[]; memory_error?: string; context?: { files?: string[]; memory_count?: number; truncated?: boolean; [key: string]: unknown } };
    }>("/development/chat", { method: "POST", body: JSON.stringify(payload) }),
};

function readModelHealthCache(): ModelHealth | null {
  try {
    const cached = JSON.parse(sessionStorage.getItem(MODEL_HEALTH_CACHE_KEY) ?? "null") as { expiresAt?: number; value?: ModelHealth } | null;
    return cached?.expiresAt && cached.expiresAt > Date.now() && cached.value ? cached.value : null;
  } catch {
    return null;
  }
}

function publishModelHealth(value: ModelHealth): void {
  try {
    sessionStorage.setItem(MODEL_HEALTH_CACHE_KEY, JSON.stringify({ expiresAt: Date.now() + 5 * 60_000, value }));
  } catch {
    // Session storage is optional; the in-memory result is still usable.
  }
  window.dispatchEvent(new CustomEvent<ModelHealth>("mantis:model-health", { detail: value }));
}

export async function checkModelHealth(force = false): Promise<ModelHealth> {
  if (!force) {
    const cached = readModelHealthCache();
    if (cached) return cached;
  }
  if (modelHealthPromise) return modelHealthPromise;
  modelHealthPromise = api.modelHealth(force)
    .then((result) => {
      const value: ModelHealth = result;
      publishModelHealth(value);
      return value;
    })
    .catch((reason: unknown) => {
      const value: ModelHealth = {
        status: "error",
        cause: reason instanceof Error ? reason.message : "Model health check failed",
      };
      publishModelHealth(value);
      return value;
    })
    .finally(() => { modelHealthPromise = null; });
  return modelHealthPromise;
}
