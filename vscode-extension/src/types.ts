export type BackendState =
  | "initializing"
  | "starting"
  | "waiting"
  | "connecting"
  | "authenticating"
  | "registering-workspace"
  | "connected"
  | "degraded"
  | "recovering"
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
  runtimeId?: string;
  recoveryAttempt?: number;
  lastHealthyAt?: string;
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
