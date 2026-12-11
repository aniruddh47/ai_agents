import type { AgentTask, ChangeSet, Conversation, DependencyManifest, FileContent, FilePreview, GitCommit, GitStatus, HistoryRecord, ProjectTemplate, SearchResult, TodoItem, WorkspaceFile } from "../types/models";

// Vite proxies relative calls in development. The absolute default is used
// when Electron loads the production bundle from a file:// origin.
const API_ROOT = import.meta.env.DEV
  ? "/api/v1"
  : (import.meta.env.VITE_API_BASE_URL ?? (window.location.protocol === "file:"
    ? "http://127.0.0.1:8001/api/v1"
    : "/api/v1"));

export type GitHubAccount = { configured: boolean; connected: boolean; username: string; avatar_url?: string; connected_at?: string; missing_configuration?: string[]; configuration_error?: string };
export type GitHubRepository = { id: number; name: string; full_name: string; description: string; private: boolean; default_branch: string; updated_at: string; html_url: string; language: string; stars: number; forks: number; open_issues: number; permissions: Record<string, boolean> };
export type GitHubIssue = { number: number; title: string; body: string; state: string; author: string; labels: string[]; updated_at: string; html_url: string };
export type GitHubPullRequest = { number: number; title: string; body: string; state: string; draft: boolean; author: string; head: string; base: string; updated_at: string; html_url: string; mergeable: boolean | null; merged: boolean };
export type GitHubNotification = { id: string; unread: boolean; reason: string; updated_at: string; title: string; type: string; repository: string; html_url: string };
export type GitHubActions = { workflows: Array<{ id: number; name: string; path: string; state: string }>; runs: Array<{ id: number; name: string; event: string; status: string; conclusion: string; branch: string; created_at: string; html_url: string }> };
export type GitHubBranch = { name: string; protected: boolean };
export type GitHubCommit = { sha: string; short_sha?: string; message: string; author: string; date?: string; html_url: string };
export type GitHubCompare = { status: string; ahead_by: number; behind_by: number; total_commits: number; commits: Array<{ sha: string; message: string; author: string; html_url: string }> };
export type GitHubCollaborator = { login: string; avatar_url: string; html_url: string; permission: string };
export type GitHubInsights = { stars: number; forks: number; watchers: number; open_issues: number; contributors: number; top_contributors: Array<{ login: string; contributions: number; html_url: string }>; recent_commit_count: number; recent_commits: Array<{ sha: string; message: string; date: string }> };
export type GitHubPullDetails = { number: number; title: string; body: string; state: string; author: string; head: string; base: string; html_url: string; mergeable: boolean | null; files: Array<{ path: string; status: string; additions: number; deletions: number; patch: string }>; reviews: Array<{ author: string; state: string; submitted_at: string; body: string }> };
export type GitHubIssueComment = { id: number; author: string; body: string; created_at: string; html_url: string };
export type GitHubJob = { id: number; name: string; status: string; conclusion: string; html_url: string; steps: Array<{ name: string; status: string; conclusion: string }> };
export type GitHubRelease = { id: number; tag_name: string; name: string; body: string; draft: boolean; prerelease: boolean; published_at: string; html_url: string; assets: Array<{ name: string; download_count: number; browser_download_url: string }> };

const GITHUB_API_ROOT = import.meta.env.VITE_GITHUB_API_BASE_URL ?? `${API_ROOT}/github`;

async function githubRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const session = await getSessionToken();
  const response = await fetch(`${GITHUB_API_ROOT}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", "X-Development-Token": session, ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({ detail: "GitHub request failed" }));
    throw new Error(typeof payload.detail === "string" ? payload.detail : "GitHub request failed");
  }
  return response.json() as Promise<T>;
}

export const githubApi = {
  account: () => githubRequest<GitHubAccount>("/account"),
  oauthStart: () => githubRequest<{ authorization_url: string }>("/oauth/start"),
  disconnect: () => githubRequest<{ status: string }>("/disconnect", { method: "POST", body: "{}" }),
  repositories: (search = "") => githubRequest<GitHubRepository[]>(`/repositories?search=${encodeURIComponent(search)}`),
  createRepository: (name: string, description: string, isPrivate: boolean) => githubRequest<GitHubRepository>("/repositories", { method: "POST", body: JSON.stringify({ name, description, private: isPrivate, confirmed: true }) }),
  repositoryContext: (repository: string) => githubRequest<{ context: string }>(`/repositories/context?repository=${encodeURIComponent(repository)}`),
  branches: (repository: string) => githubRequest<GitHubBranch[]>(`/branches?repository=${encodeURIComponent(repository)}`),
  createBranch: (repository: string, name: string) => githubRequest<GitHubBranch>("/branches", { method: "POST", body: JSON.stringify({ repository, name, confirmed: true }) }),
  commits: (repository: string, branch = "") => githubRequest<GitHubCommit[]>(`/commits?repository=${encodeURIComponent(repository)}&branch=${encodeURIComponent(branch)}`),
  compare: (repository: string, base: string, head: string) => githubRequest<GitHubCompare>(`/compare?repository=${encodeURIComponent(repository)}&base=${encodeURIComponent(base)}&head=${encodeURIComponent(head)}`),
  collaborators: (repository: string) => githubRequest<GitHubCollaborator[]>(`/collaborators?repository=${encodeURIComponent(repository)}`),
  insights: (repository: string) => githubRequest<GitHubInsights>(`/insights?repository=${encodeURIComponent(repository)}`),
  issues: (repository: string, state: "open" | "closed" | "all" = "open", search = "") => githubRequest<GitHubIssue[]>(`/issues?repository=${encodeURIComponent(repository)}&state=${state}&search=${encodeURIComponent(search)}`),
  createIssue: (repository: string, title: string, body: string, labels: string[] = [], assignees: string[] = []) => githubRequest<GitHubIssue>("/issues", { method: "POST", body: JSON.stringify({ repository, title, body, labels, assignees, confirmed: true }) }),
  updateIssue: (repository: string, number: number, values: { state?: "open" | "closed"; title?: string; body?: string; labels?: string[]; assignees?: string[] }) => githubRequest<GitHubIssue>("/issues", { method: "PATCH", body: JSON.stringify({ repository, number, state: values.state ?? "open", title: values.title ?? "", body: values.body ?? "", labels: values.labels, assignees: values.assignees, confirmed: true }) }),
  issueComments: (repository: string, number: number) => githubRequest<GitHubIssueComment[]>(`/issues/${number}/comments?repository=${encodeURIComponent(repository)}`),
  commentIssue: (repository: string, number: number, body: string) => githubRequest<GitHubIssueComment>("/issues/comments", { method: "POST", body: JSON.stringify({ repository, number, body, confirmed: true }) }),
  pulls: (repository: string, state: "open" | "closed" | "all" = "open") => githubRequest<GitHubPullRequest[]>(`/pulls?repository=${encodeURIComponent(repository)}&state=${state}`),
  pullDetails: (repository: string, number: number) => githubRequest<GitHubPullDetails>(`/pulls/${number}?repository=${encodeURIComponent(repository)}`),
  createPull: (repository: string, title: string, body: string, head: string, base: string, draft = false) => githubRequest<GitHubPullRequest>("/pulls", { method: "POST", body: JSON.stringify({ repository, title, body, head, base, draft, confirmed: true }) }),
  updatePull: (repository: string, number: number, state: "open" | "closed") => githubRequest<GitHubPullRequest>("/pulls", { method: "PATCH", body: JSON.stringify({ repository, number, state, confirmed: true }) }),
  reviewPull: (repository: string, number: number, event: "APPROVE" | "REQUEST_CHANGES" | "COMMENT", body: string) => githubRequest<{ id: number; state: string; html_url: string }>("/pulls/reviews", { method: "POST", body: JSON.stringify({ repository, number, event, body, confirmed: true }) }),
  mergePull: (repository: string, number: number, method: "merge" | "squash" | "rebase") => githubRequest<{ merged: boolean; message: string; sha: string }>("/pulls/merge", { method: "POST", body: JSON.stringify({ repository, number, method, confirmed: true }) }),
  commentPull: (repository: string, number: number, body: string) => githubRequest<GitHubIssueComment>("/pulls/comments", { method: "POST", body: JSON.stringify({ repository, number, body, confirmed: true }) }),
  actions: (repository: string) => githubRequest<GitHubActions>(`/actions?repository=${encodeURIComponent(repository)}`),
  workflowJobs: (repository: string, runId: number) => githubRequest<GitHubJob[]>(`/actions/runs/${runId}/jobs?repository=${encodeURIComponent(repository)}`),
  workflowLogs: (repository: string, runId: number) => githubRequest<{ logs: string }>(`/actions/runs/${runId}/logs?repository=${encodeURIComponent(repository)}`),
  dispatchWorkflow: (repository: string, workflow: string, ref: string, inputs: Record<string, string> = {}) => githubRequest<{ status: string }>("/actions/dispatch", { method: "POST", body: JSON.stringify({ repository, workflow, ref, inputs, confirmed: true }) }),
  updateWorkflowRun: (repository: string, runId: number, action: "cancel" | "rerun-failed-jobs") => githubRequest<{ status: string }>("/actions/run", { method: "POST", body: JSON.stringify({ repository, run_id: runId, action, confirmed: true }) }),
  releases: (repository: string) => githubRequest<GitHubRelease[]>(`/releases?repository=${encodeURIComponent(repository)}`),
  createRelease: (repository: string, tag: string, name: string, body: string, draft: boolean, prerelease: boolean) => githubRequest<GitHubRelease>("/releases", { method: "POST", body: JSON.stringify({ repository, tag, name, body, draft, prerelease, confirmed: true }) }),
  updateRelease: (repository: string, release_id: number, tag: string, name: string, body: string, draft: boolean, prerelease: boolean) => githubRequest<GitHubRelease>("/releases", { method: "PATCH", body: JSON.stringify({ repository, release_id, tag, name, body, draft, prerelease, confirmed: true }) }),
  deleteRelease: (repository: string, release_id: number) => githubRequest<{ status: string }>("/releases", { method: "DELETE", body: JSON.stringify({ repository, release_id, confirmed: true }) }),
  notifications: () => githubRequest<GitHubNotification[]>("/notifications"),
  markNotificationRead: (thread_id: string) => githubRequest<{ status: string }>("/notifications/read", { method: "POST", body: JSON.stringify({ thread_id }) }),
};

let sessionToken: string | null = null;
let sessionPromise: Promise<string> | null = null;
const MODEL_HEALTH_CACHE_KEY = "mantis-model-health";
let modelHealthPromise: Promise<ModelHealth> | null = null;

export type ModelHealth = {
  status: "ok" | "error";
  cause?: string;
  latencyMs?: number;
};

export type ModelProfileInfo = {
  name: string;
  model_id: string;
  provider: string;
  purpose: string;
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
  return response.json() as Promise<T>;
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
  }
}

export const api = {
  health: () => request<{ status: string; application: string; agent_id: string; model_id: string }>("/development/health"),
  testModel: (prompt = "Reply with exactly READY.") => request<{ status: string; model_used: string; content: string; latency_ms: number }>("/models/test", {
    method: "POST",
    body: JSON.stringify({ profile: "reasoning", prompt }),
  }),
  models: () => request<{ profiles: ModelProfileInfo[] }>("/models"),
  openWorkspace: (workspacePath: string, includeExcluded = false, trusted = false) =>
    request<{ workspace_id: string; name: string; workspace_path: string; files: WorkspaceFile[] }>("/development/workspaces/open", {
      method: "POST",
      body: JSON.stringify({ workspace_path: workspacePath, include_excluded: includeExcluded, trusted }),
    }),
  workspaceRoots: () => request<{ roots: string[]; policy_configured: boolean }>("/development/workspaces/roots"),
  cloneRepository: (url: string, targetPath: string) => request<{ output: string }>("/development/git/clone", { method: "POST", body: JSON.stringify({ url, target_path: targetPath }) }),
  templates: () => request<ProjectTemplate[]>("/development/templates"),
  createTemplate: (workspaceId: string, templateId: string, targetPath: string) => request<{ template_id: string; target_path: string; files: string[] }>(`/development/workspaces/${workspaceId}/templates/create`, { method: "POST", body: JSON.stringify({ template_id: templateId, target_path: targetPath }) }),
  dependencies: (workspaceId: string) => request<DependencyManifest[]>(`/development/workspaces/${workspaceId}/dependencies`),
  todos: (workspaceId: string) => request<TodoItem[]>(`/development/workspaces/${workspaceId}/todos`),
  history: (workspaceId: string, path?: string) => request<HistoryRecord[]>(`/development/workspaces/${workspaceId}/history${path ? `?path=${encodeURIComponent(path)}` : ""}`),
  recordHistory: (workspaceId: string, path: string, content: string) => request<HistoryRecord>(`/development/workspaces/${workspaceId}/history`, { method: "POST", body: JSON.stringify({ path, content }) }),
  restoreHistory: (workspaceId: string, versionId: string) => request<HistoryRecord>(`/development/workspaces/${workspaceId}/history/${versionId}/restore`, { method: "POST", body: JSON.stringify({}) }),
  diagnostics: () => request<Array<{ created_at: string; level: string; message: string }>>("/development/diagnostics"),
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
  gitDiffContents: (workspaceId: string, filePath: string, scope: "working" | "staged" | "head" = "working") => request<{ original: string; modified: string }>(`/development/workspaces/${workspaceId}/git/diff-contents?scope=${scope}&path=${encodeURIComponent(filePath)}`),
  gitStage: (workspaceId: string, paths: string[]) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/stage`, { method: "POST", body: JSON.stringify({ paths }) }),
  gitUnstage: (workspaceId: string, paths: string[]) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/unstage`, { method: "POST", body: JSON.stringify({ paths }) }),
  gitStageAll: (workspaceId: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/stage-all`, { method: "POST" }),
  gitUnstageAll: (workspaceId: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/unstage-all`, { method: "POST" }),
  gitDiscard: (workspaceId: string, paths: string[]) => request<{ output: string; checkpoint_id: string | null }>(`/development/workspaces/${workspaceId}/git/discard`, { method: "POST", body: JSON.stringify({ paths }) }),
  gitCommit: (workspaceId: string, message: string, amend = false, signoff = false) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/commit`, { method: "POST", body: JSON.stringify({ message, amend, signoff, confirmed: amend }) }),
  gitInit: (workspaceId: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/init`, { method: "POST" }),
  gitBranches: (workspaceId: string) => request<{ current: string | null; branches: Array<{ name: string; current: boolean; remote?: boolean; upstream?: string }> }>(`/development/workspaces/${workspaceId}/git/branches`),
  gitCreateBranch: (workspaceId: string, name: string, checkout = true) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/branch/create`, { method: "POST", body: JSON.stringify({ name, checkout }) }),
  gitCheckout: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/branch/checkout`, { method: "POST", body: JSON.stringify({ name }) }),
  gitDeleteBranch: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/branch/delete`, { method: "POST", body: JSON.stringify({ name, confirmed: true }) }),
  gitRenameBranch: (workspaceId: string, old_name: string, new_name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/branch/rename`, { method: "PATCH", body: JSON.stringify({ old_name, new_name }) }),
  gitMerge: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/merge`, { method: "POST", body: JSON.stringify({ name, confirmed: true }) }),
  gitRebase: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/rebase`, { method: "POST", body: JSON.stringify({ name, confirmed: true }) }),
  gitStash: (workspaceId: string, action: "list" | "push" | "apply" | "pop" | "drop", name?: string, confirmed = false) => request<Array<{ ref: string; message: string }> | { output: string }>(`/development/workspaces/${workspaceId}/git/stash`, { method: "POST", body: JSON.stringify({ action, name, confirmed }) }),
  gitRemote: (workspaceId: string, action: "fetch" | "pull" | "push", remote = "origin", branch?: string, confirmed = false) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/remote`, { method: "POST", body: JSON.stringify({ action, remote, branch, confirmed }) }),
  gitShowCommit: (workspaceId: string, commit: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/commit/${encodeURIComponent(commit)}`),
  gitBlame: (workspaceId: string, filePath: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/blame?path=${encodeURIComponent(filePath)}`),
  gitHistory: (workspaceId: string) => request<GitCommit[]>(`/development/workspaces/${workspaceId}/git/history`),
  gitRemotes: (workspaceId: string) => request<Array<{ name: string; fetch_url: string; push_url: string }>>(`/development/workspaces/${workspaceId}/git/remotes`),
  gitConfigureRemote: (workspaceId: string, name: string, url: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/remotes`, { method: "PUT", body: JSON.stringify({ name, url }) }),
  gitSetUpstream: (workspaceId: string, remote: string, branch: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/upstream`, { method: "POST", body: JSON.stringify({ action: "push", remote, branch, confirmed: true }) }),
  gitPublishBranch: (workspaceId: string, remote: string, branch: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/publish`, { method: "POST", body: JSON.stringify({ action: "push", remote, branch, confirmed: true }) }),
  gitTags: (workspaceId: string) => request<Array<{ name: string; date: string; message: string }>>(`/development/workspaces/${workspaceId}/git/tags`),
  gitCreateTag: (workspaceId: string, name: string, target?: string, message = "") => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/tags`, { method: "POST", body: JSON.stringify({ name, target, message, confirmed: true }) }),
  gitDeleteTag: (workspaceId: string, name: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/tags/${encodeURIComponent(name)}?confirmed=true`, { method: "DELETE" }),
  gitRevert: (workspaceId: string, commit: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/revert`, { method: "POST", body: JSON.stringify({ commit, confirmed: true }) }),
  gitCherryPick: (workspaceId: string, commit: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/cherry-pick`, { method: "POST", body: JSON.stringify({ commit, confirmed: true }) }),
  gitReset: (workspaceId: string, commit: string, mode: "soft" | "mixed") => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/reset`, { method: "POST", body: JSON.stringify({ commit, mode, confirmed: true }) }),
  gitConflictStages: (workspaceId: string, path: string) => request<{ base: string | null; current: string | null; incoming: string | null }>(`/development/workspaces/${workspaceId}/git/conflict?path=${encodeURIComponent(path)}`),
  gitResolveConflict: (workspaceId: string, path: string, resolution: "current" | "incoming" | "both" | "manual", content?: string) => request<{ output: string }>(`/development/workspaces/${workspaceId}/git/conflict/resolve`, { method: "POST", body: JSON.stringify({ path, resolution, content, confirmed: true }) }),
  proposeEdit: (payload: { task_id: string; workspace_id: string; task: string; current_file?: string; current_content?: string; selection?: string; context_refs?: string[] }) => request<ChangeSet>("/development/edit/propose", { method: "POST", body: JSON.stringify(payload) }),
  applyEdit: (taskId: string, paths: string[] = [], unsavedPaths: string[] = []) => request<ChangeSet>(`/development/edit/${taskId}/apply`, { method: "POST", body: JSON.stringify({ paths, unsaved_paths: unsavedPaths }) }),
  rejectEdit: (taskId: string, paths: string[] = []) => request<ChangeSet>(`/development/edit/${taskId}/reject`, { method: "POST", body: JSON.stringify({ paths }) }),
  undoEdit: (taskId: string) => request<{ status: string; task_id: string }>(`/development/edit/${taskId}/undo`, { method: "POST", body: JSON.stringify({}) }),
  startAgent: (payload: { task_id: string; workspace_id: string; task: string; current_file?: string; selection?: string; context_refs?: string[]; model_profile?: string }) => request<AgentTask>("/development/agent/start", { method: "POST", body: JSON.stringify(payload) }),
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
    current_file?: string;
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
      metadata?: { intent?: string; options?: string[]; permission?: string };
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
  modelHealthPromise = api.testModel()
    .then((result) => {
      const value: ModelHealth = { status: "ok", latencyMs: result.latency_ms };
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
