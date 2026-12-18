export type BackendState =
  | "initializing"
  | "starting"
  | "waiting"
  | "connecting"
  | "authenticating"
  | "registering-workspace"
  | "connected"
  | "reconnecting"
  | "unavailable"
  | "failed"
  | "offline"
  | "authentication-failed"
  | "python-unavailable"
  | "configuration-required"
  | "stopped";

export interface BackendStatus {
  state: BackendState;
  url: string;
  owned: boolean;
  offlineTestMode: boolean;
  message?: string;
  provider?: string;
  attempt?: number;
}

export interface ConversationMessage {
  message_id?: string;
  role: "user" | "assistant";
  content: string;
  model?: string | null;
  usage?: Record<string, number>;
  latency_ms?: number | null;
}

export interface Conversation {
  conversation_id: string;
  title: string;
  workspace_id?: string | null;
  created_at: string;
  updated_at: string;
  messages: ConversationMessage[];
}

export interface ChatResult {
  task_id: string;
  mode: "ask" | "plan";
  answer: string;
  model_used: string;
  context_files: string[];
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
  latency_ms: number;
  metadata?: Record<string, unknown>;
}

export interface WorkspaceResponse {
  workspace_id: string;
  name: string;
  workspace_path: string;
  files: Array<{ path: string; kind: "file" | "directory"; size: number }>;
  indexing?: Record<string, unknown>;
  files_complete?: boolean;
}

export interface ProposedChange {
  change_id: string;
  path: string;
  change_type: "create" | "modify";
  proposed_content: string;
  explanation: string;
  status: "pending" | "approved" | "rejected" | "applied" | "conflict";
  validation_errors: string[];
  additions: number;
  deletions: number;
}

export interface ChangeSet {
  task_id: string;
  workspace_id: string;
  summary: string;
  changes: ProposedChange[];
  status: "pending" | "applied" | "rejected" | "conflict" | "partial";
  checkpoint_id: string | null;
}

export interface GitHubAccount {
  configured: boolean;
  connected: boolean;
  username: string;
  missing_configuration?: string[];
  configuration_error?: string;
}

export interface GitHubRepository {
  id: number;
  name: string;
  full_name: string;
  description: string;
  private: boolean;
  default_branch: string;
  html_url: string;
  language: string;
  updated_at: string;
}

export interface GitHubWorkItem {
  number: number;
  title: string;
  body: string;
  state: string;
  html_url: string;
  author: string;
  head?: string;
  base?: string;
  draft?: boolean;
}
