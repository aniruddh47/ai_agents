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
  mode: "auto" | "ask" | "plan";
  answer: string;
  model_used: string;
  provider?: string;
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
  provider_status?: Record<string, {
    provider?: string;
    model_id?: string;
    updated_at?: string;
    rate_limits?: Record<string, string>;
  }>;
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

export interface PlanningStep {
  step_id: string;
  order: number;
  title: string;
  description: string;
  expected_result: string;
  file_paths: string[];
  proposed_operation: string;
  dependencies: string[];
  verification_method: string;
  approval_required: boolean;
  risk: "low" | "medium" | "high";
  status: string;
}

export interface AgentPlan {
  plan_id: string;
  task_id: string;
  workspace_id?: string | null;
  conversation_id?: string | null;
  original_request: string;
  execution_engine?: "legacy" | "agent_loop";
  approve_once?: boolean;
  objective: string;
  scope: string;
  constraints: string[];
  assumptions: string[];
  relevant_project_evidence: Array<Record<string, unknown>>;
  existing_files: string[];
  proposed_files: string[];
  steps: PlanningStep[];
  status: string;
  revision: number;
  created_at: string;
  updated_at: string;
  approval: Record<string, unknown>;
  analysis_summary: string;
  clarification_question?: string | null;
  clarification_options: string[];
  language: string;
  usage: Record<string, number>;
  context_files_used: string[];
  content_hash: string;
  revisions: Array<Record<string, unknown>>;
}

export type ExecutionStatus = "PENDING" | "READY" | "RUNNING" | "WAITING_FOR_APPROVAL" | "WAITING_FOR_USER" | "WAITING_FOR_PROVIDER" | "COMPLETED" | "FAILED" | "BLOCKED" | "PAUSED" | "CANCELLED";

export interface ExecutionStep {
  step_id: string;
  plan_id: string;
  title: string;
  description: string;
  dependencies: string[];
  status: ExecutionStatus;
  input_context: string;
  output_summary: string;
  started_at?: string | null;
  completed_at?: string | null;
  error?: string | null;
  retry_count: number;
  affected_files: string[];
  proposal_id?: string | null;
  command_id?: string | null;
  approval_required: boolean;
}

export type CommandRecord = {
  command_id: string;
  execution_id: string;
  step_id: string;
  workspace_id: string;
  conversation_id?: string | null;
  tool_id: string;
  command: string[];
  cwd: string;
  runtime: string;
  environment_policy: string;
  expected_effects: string;
  risk: "READ_ONLY" | "PROJECT_MUTATION" | "HIGH_RISK" | "BLOCKED";
  can_modify_files: boolean;
  timeout_seconds: number;
  payload_hash: string;
  approval_state: "PENDING" | "APPROVED" | "REJECTED" | "CANCELLED";
  execution_state: "NOT_STARTED" | "RUNNING" | "COMPLETED" | "FAILED" | "TIMED_OUT" | "CANCELLED" | "INTERRUPTED";
  created_at: string;
  approved_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  exit_code?: number | null;
  stdout: string;
  stderr: string;
  output_truncated: boolean;
  error?: string | null;
  pid?: number | null;
};

export interface ExecutionRecord {
  execution_id: string;
  plan_id: string;
  task_id: string;
  workspace_id?: string | null;
  conversation_id?: string | null;
  plan_revision: number;
  plan_content_hash: string;
  original_request: string;
  execution_engine: "legacy" | "agent_loop";
  status: ExecutionStatus;
  current_step_id?: string | null;
  steps: ExecutionStep[];
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  completed_at?: string | null;
  error?: string | null;
  question?: string | null;
  retry_count: number;
  cancellation_requested: boolean;
  pause_requested: boolean;
  logs: string[];
  commands: CommandRecord[];
}

export interface WorkspaceResponse {
  workspace_id: string;
  name: string;
  workspace_path: string;
  files: Array<{ path: string; kind: "file" | "directory"; size: number }>;
  indexing?: Record<string, unknown>;
  files_complete?: boolean;
}
