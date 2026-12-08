import type { AgentTask, ChangeSet, FileContent, FilePreview, GitCommit, GitStatus, SearchResult, WorkspaceFile } from "../types/models";

// Vite proxies relative calls in development. The absolute default is used
// when Electron loads the production bundle from a file:// origin.
const API_ROOT = import.meta.env.DEV
  ? "/api/v1"
  : (import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8001/api/v1");

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_ROOT}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({ detail: "Request failed" }));
    throw new Error(typeof payload.detail === "string" ? payload.detail : payload.detail?.message ?? "Request failed");
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: () => request<{ status: string; environment: string; provider: string }>("/development/health"),
  testModel: (prompt = "Reply with exactly READY.") => request<{ status: string; model_used: string; content: string; latency_ms: number }>("/models/test", {
    method: "POST",
    body: JSON.stringify({ profile: "reasoning", prompt }),
  }),
  openWorkspace: (workspacePath: string, includeExcluded = false) =>
    request<{ workspace_id: string; name: string; files: WorkspaceFile[] }>("/development/workspaces/open", {
      method: "POST",
      body: JSON.stringify({ workspace_path: workspacePath, include_excluded: includeExcluded }),
    }),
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
  search: (workspaceId: string, query: string) =>
    request<SearchResult[]>(`/development/workspaces/${workspaceId}/search`, {
      method: "POST",
      body: JSON.stringify({ query, max_results: 100 }),
    }),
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
  gitStatus: (workspaceId: string) => request<GitStatus>(`/development/workspaces/${workspaceId}/git/status`),
  gitDiff: (workspaceId: string, filePath?: string) => request<{ diff: string }>(`/development/workspaces/${workspaceId}/git/diff${filePath ? `?path=${encodeURIComponent(filePath)}` : ""}`),
  gitStage: (workspaceId: string, paths: string[]) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/stage`, { method: "POST", body: JSON.stringify({ paths }) }),
  gitUnstage: (workspaceId: string, paths: string[]) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/unstage`, { method: "POST", body: JSON.stringify({ paths }) }),
  gitHistory: (workspaceId: string) => request<GitCommit[]>(`/development/workspaces/${workspaceId}/git/history`),
  proposeEdit: (payload: { task_id: string; workspace_id: string; task: string; current_file?: string; selection?: string; context_refs?: string[] }) => request<ChangeSet>("/development/edit/propose", { method: "POST", body: JSON.stringify(payload) }),
  applyEdit: (taskId: string, paths: string[] = []) => request<ChangeSet>(`/development/edit/${taskId}/apply`, { method: "POST", body: JSON.stringify({ paths }) }),
  rejectEdit: (taskId: string, paths: string[] = []) => request<ChangeSet>(`/development/edit/${taskId}/reject`, { method: "POST", body: JSON.stringify({ paths }) }),
  undoEdit: (taskId: string) => request<{ status: string; task_id: string }>(`/development/edit/${taskId}/undo`, { method: "POST", body: JSON.stringify({}) }),
  startAgent: (payload: { task_id: string; workspace_id: string; task: string; current_file?: string; selection?: string; context_refs?: string[] }) => request<AgentTask>("/development/agent/start", { method: "POST", body: JSON.stringify(payload) }),
  approveAgent: (taskId: string, paths: string[] = []) => request<AgentTask>(`/development/agent/${taskId}/approve`, { method: "POST", body: JSON.stringify({ paths }) }),
  cancelAgent: (taskId: string) => request<AgentTask>(`/development/agent/${taskId}/cancel`, { method: "POST", body: JSON.stringify({}) }),
  chat: (payload: {
    task_id: string;
    task: string;
    mode: "ask" | "plan";
    workspace_id?: string;
    current_file?: string;
    selection?: string;
    context_refs?: string[];
  }) =>
    request<{
      task_id: string;
      mode: "ask" | "plan";
      answer: string;
      model_used: string;
      context_files: string[];
      usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
      latency_ms: number;
    }>("/development/chat", { method: "POST", body: JSON.stringify(payload) }),
};
