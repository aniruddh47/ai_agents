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

export interface UsageSnapshot {
  authorized?: boolean;
  live_calls_enabled?: boolean;
  active_model_profile?: string;
  connection_status?: string;
  session_cost_usd?: string;
  daily_cost_usd?: string;
  total_cost_usd?: string;
  remaining_demo_budget_usd?: string;
  limits_usd?: Record<string, string>;
  provider_balance_available?: boolean;
  purchased_credit_reference_usd?: string | null;
  estimated_remaining_purchased_credits_usd?: string | null;
  reserved_cost_usd?: string;
  reconciled_cost_usd?: string;
  total_requests?: number;
  successful_requests?: number;
  failed_requests?: number;
  input_tokens?: number;
  output_tokens?: number;
  total_tokens?: number;
  cache_read_input_tokens?: number;
  cache_creation_input_tokens?: number;
  average_latency_ms?: number;
  model_usage?: Array<Record<string, unknown>>;
  request_history?: Array<Record<string, unknown>>;
  daily_usage?: Array<Record<string, unknown>>;
  session_usage?: Record<string, number | string>;
  today_usage?: Record<string, number | string>;
  month_usage?: Record<string, number | string>;
  active_provider?: string;
  active_provider_live?: boolean;
  mock_usage_non_billable?: boolean;
  spending_persistence?: string;
}

export interface OptimizationSnapshot {
  metrics: Record<string, number>;
  scope: string;
  source: string;
  persistence: string;
  historical: boolean;
  billable: boolean;
  runtime_started_at?: string;
}

export interface WorkspaceResponse {
  workspace_id: string;
  name: string;
  workspace_path: string;
  files: Array<{ path: string; kind: "file" | "directory"; size: number }>;
  indexing?: Record<string, unknown>;
  files_complete?: boolean;
}
