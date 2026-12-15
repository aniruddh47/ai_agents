export type View = "explorer" | "search" | "source-control" | "github" | "extensions" | "problems" | "productivity" | "developer-tools" | "assistant" | "agent-insights" | "ai-usage" | "settings";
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
  original_path?: string | null;
  section?: "staged" | "changes" | "untracked" | "conflicts" | "staged_and_changed";
  conflict?: boolean;
}

export interface GitStatus {
  is_repository: boolean;
  branch: string | null;
  upstream?: string | null;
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
  short_hash?: string;
  author?: string;
  date: string;
  message: string;
  parents?: string;
  graph?: string;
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
  status: "running" | "pending_plan" | "awaiting_user" | "pending_command" | "pending_approval" | "applied" | "completed" | "rejected" | "cancelled" | "failed";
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
  sources?: Array<{ title: string; url: string }>;
  inspected_files: string[];
  modified_files: string[];
  verification_status: "not_started" | "awaiting_approval" | "running" | "passed" | "failed" | "skipped";
  verification_attempts: Array<{ name: string; attempt: number; status: "success" | "failed" | "timeout" | "cancelled" | "environment_error"; command: string[]; exit_code: number | null; stdout: string; stderr: string; duration_ms: number; error_category?: string | null; truncated: boolean }>;
  pending_command_purpose: "agent" | "verification";
  repair_attempts: number;
  retry_limit: number;
  evaluation: AgentEvaluation;
}

export interface AgentEvaluation {
  requirements_completed: boolean;
  code_correctness: string;
  tests_passed: number;
  tests_failed: number;
  checks_passed?: number;
  checks_failed?: number;
  project_compatibility: string;
  regression_risks: string;
  remaining_limitations: string[];
  evidence: string[];
}

export interface AgentTaskHistory {
  task_id: string; task: string; model_profile: string; internet_access: boolean; summary: string; status: string; created_at: string; updated_at: string;
  duration_ms: number; execution_ms: number; retries: number; token_usage: Record<string, number>;
  model_calls: number; tool_calls: number; failed_tool_calls: number; api_failures: number;
  modified_files: string[]; verification_attempts: AgentTask["verification_attempts"];
  command_result?: { command: string[]; exit_code: number | null; stdout: string; stderr: string; duration_ms: number; status?: string } | null;
  unresolved_error?: string | null; evaluation: AgentEvaluation;
}

export interface AgentMetrics {
  total_tasks: number; completed_tasks: number; completion_rate: number; test_pass_rate: number | null;
  average_response_ms: number; average_execution_ms: number; retry_count: number;
  failed_tool_calls: number; token_usage: Record<string, number>; api_failures: number; failed_tasks: number;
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
