export type View = "explorer" | "search" | "source-control" | "assistant" | "settings";
export type MantisMode = "ask" | "plan" | "edit" | "agent";

export interface WorkspaceFile {
  path: string;
  kind: "file" | "directory";
  size: number;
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

export interface GitFileStatus {
  index: string;
  worktree: string;
  path: string;
}

export interface GitStatus {
  is_repository: boolean;
  branch: string | null;
  files: GitFileStatus[];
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
}

export interface ProposedChange {
  path: string;
  change_type: "create" | "modify";
  original_hash: string | null;
  proposed_content: string;
  explanation: string;
  status: "pending" | "approved" | "rejected" | "applied" | "conflict";
  validation_errors: string[];
}

export interface ChangeSet {
  task_id: string;
  summary: string;
  changes: ProposedChange[];
  model_used: string;
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
  latency_ms: number;
  status: "pending" | "applied" | "rejected" | "conflict";
  checkpoint_id: string | null;
}

export interface AgentTask {
  task_id: string;
  status: "pending_approval" | "applied" | "rejected" | "cancelled" | "failed";
  progress: string[];
  plan: string;
  changes: ChangeSet | null;
  error?: string | null;
}

