export type View = "explorer" | "search" | "source-control" | "problems" | "productivity" | "assistant" | "settings";
export type MantisMode = "ask" | "plan" | "edit" | "agent";

export interface WorkspaceFile {
  path: string;
  kind: "file" | "directory";
  size: number;
}

export interface ProjectTemplate {
  id: string;
  name: string;
  description: string;
}

export interface DependencyManifest {
  manifest: string;
  manager: string;
  dependencies: string[];
  install_command: string[];
  outdated_status: "not_checked" | "available" | "unavailable";
}

export interface TodoItem {
  path: string;
  line: number;
  kind: "TODO" | "FIXME";
  text: string;
}

export interface HistoryRecord {
  version_id: string;
  path: string;
  hash: string;
  created_at: string;
}

export interface FileContent {
  path: string;
  content: string;
  language: string;
  size: number;
}

export interface FilePreview {
  path: string;
  kind: "text" | "image" | "binary";
  content?: string | null;
  mime_type?: string | null;
  message?: string | null;
  language: string;
  size: number;
}

export interface SearchResult {
  path: string;
  line: number;
  preview: string;
}

export interface CodeSymbol {
  path: string;
  name: string;
  kind: string;
  line: number;
  column: number;
  signature: string;
  container: string;
}

export interface CodeIndexStatus {
  status: "not_indexed" | "indexing" | "ready" | "error";
  workspace_root: string;
  indexed_at: string | null;
  file_count: number;
  symbol_count: number;
  chunk_count: number;
  error?: string | null;
}

export interface EditorProblem {
  path: string;
  line: number;
  column: number;
  message: string;
  severity: 1 | 2 | 3 | 4;
  source?: string;
}

export interface GitFileStatus {
  index: string;
  worktree: string;
  path: string;
  section?: "staged" | "changes" | "untracked" | "conflicts" | "staged_and_changed";
  conflict?: boolean;
}

export interface GitStatus {
  is_repository: boolean;
  branch: string | null;
  ahead?: number;
  behind?: number;
  files: GitFileStatus[];
  staged?: GitFileStatus[];
  changes?: GitFileStatus[];
  untracked?: GitFileStatus[];
  conflicts?: GitFileStatus[];
}

export interface GitCommit {
  hash: string;
  date: string;
  message: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  contextFiles?: string[];
  model?: string;
  latencyMs?: number;
  intent?: "chat" | "question" | "small_edit" | "multi_step_task" | "ambiguous";
}

export interface Conversation {
  conversation_id: string;
  title: string;
  workspace_id: string | null;
  created_at: string;
  updated_at: string;
  messages: Array<{ message_id: string; role: "user" | "assistant"; content: string; model?: string | null; usage?: Record<string, number>; latency_ms?: number | null; created_at: string }>;
}

export interface ProposedChange {
  change_id: string;
  path: string;
  change_type: "create" | "modify";
  original_hash: string | null;
  proposed_content: string;
  explanation: string;
  status: "pending" | "approved" | "rejected" | "applied" | "conflict";
  validation_errors: string[];
  validation_status: "valid" | "invalid";
  additions: number;
  deletions: number;
}

export interface ChangeSet {
  change_set_id: string;
  task_id: string;
  workspace_id: string;
  instruction: string;
  summary: string;
  changes: ProposedChange[];
  model_used: string;
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
  latency_ms: number;
  status: "pending" | "applied" | "rejected" | "conflict" | "partial";
  checkpoint_id: string | null;
  validation_results: string[];
  created_at: string;
  model_calls: number;
  execution_time_ms: number;
  progress: string[];
}

export interface AgentTask {
  task_id: string;
  conversation_id?: string | null;
  status: "queued" | "running" | "waiting_for_provider" | "waiting_for_user" | "waiting_for_approval" | "paused" | "pending_plan" | "awaiting_user" | "pending_command" | "pending_approval" | "applied" | "completed" | "rejected" | "cancelled" | "failed";
  progress: string[];
  plan: string;
  changes: ChangeSet | null;
  error?: string | null;
  pending_command?: AgentCommand | null;
  command_result?: AgentCommandResult | null;
  checklist: Array<{ item: string; status: "pending" | "in_progress" | "done" }>;
  question?: string | null;
  options: string[];
  model_profile: string;
  model_used?: string | null;
  routing_metadata?: Record<string, unknown>;
  next_retry_at?: number | null;
  acceptance_record?: Array<{ criterion: string; status: string; evidence: string }>;
  memory_proposals: MemoryProposal[];
  memory_error?: string | null;
  execution_status?: "queued" | "in_progress" | "waiting" | "completed" | "failed" | "cancelled";
  change_status?: "not_applicable" | "proposed" | "applied" | "rejected" | "partially_applied";
  verification_status?: "not_applicable" | "pending" | "verified" | "failed" | "stale";
  verification_evidence?: Array<Record<string, unknown>>;
  context_files_used?: string[];
  memory_used?: number;
  symbols_found?: number;
  diagnostics?: Array<Record<string, unknown>>;
  debug_stage?: string;
  correction_attempt?: number;
  correction_budget?: Record<string, number>;
  correction_history?: Array<Record<string, unknown>>;
  checkpoint_available?: boolean;
  verification_command?: string[];
  affected_files?: string[];
  remaining_failures?: string[];
}

export interface AgentCommand {
  command: string[];
  cwd: string;
  timeout_seconds: number;
  approval_key: string;
}

export interface AgentCommandResult {
  command: string[];
  exit_code: number | null;
  stdout: string;
  stderr: string;
  duration_ms: number;
  truncated: boolean;
}

export interface MemoryProposal {
  proposal_id: string;
  workspace_key: string;
  action: "add" | "update" | "remove";
  fact: string;
  reason: string;
  existing_fact?: string | null;
  status: "pending" | "approved" | "rejected";
  created_at: string;
  resolved_at?: string | null;
}

export interface MemoryState {
  content: string;
  entries: string[];
  proposals: MemoryProposal[];
}

