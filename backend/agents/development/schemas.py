"""Pydantic contracts for Mantis development requests."""

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


DevelopmentMode = Literal["ask", "plan", "edit", "agent"]


class WorkspaceOpenRequest(BaseModel):
    workspace_path: str = Field(min_length=1, max_length=4_000)
    include_excluded: bool = False
    trusted: bool = False


class WorkspaceFile(BaseModel):
    path: str
    kind: Literal["file", "directory"]
    size: int = 0


class WorkspaceResponse(BaseModel):
    workspace_id: str
    name: str
    workspace_path: str
    files: list[WorkspaceFile]
    indexing: dict[str, Any] = Field(default_factory=dict)
    edit_recovery: list[dict[str, Any]] = Field(default_factory=list)
    files_complete: bool = True


class WorkspaceRootsResponse(BaseModel):
    roots: list[str] = Field(default_factory=list)
    policy_configured: bool = False


class TemplateInfo(BaseModel):
    id: str
    name: str
    description: str


class TemplateCreateRequest(BaseModel):
    template_id: str = Field(min_length=1, max_length=80)
    target_path: str = Field(min_length=1, max_length=4_000)


class TemplateCreateResponse(BaseModel):
    template_id: str
    target_path: str
    files: list[str]


class DependencyManifest(BaseModel):
    manifest: str
    manager: str
    dependencies: list[str] = Field(default_factory=list)
    install_command: list[str] = Field(default_factory=list)
    outdated_status: Literal["not_checked", "available", "unavailable"] = "not_checked"


class TodoItem(BaseModel):
    path: str
    line: int
    kind: Literal["TODO", "FIXME"]
    text: str


class HistoryRecord(BaseModel):
    version_id: str
    path: str
    hash: str
    created_at: str


class HistoryRecordRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4_000)
    content: str = Field(max_length=2_000_000)


class FileContentResponse(BaseModel):
    path: str
    content: str
    language: str
    size: int


class FilePreviewResponse(BaseModel):
    path: str
    kind: Literal["text", "image", "binary"]
    content: str | None = None
    mime_type: str | None = None
    message: str | None = None
    language: str = "plaintext"
    size: int


class SaveFileRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4_000)
    content: str = Field(max_length=2_000_000)


class WorkspacePathRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4_000)


class MoveWorkspacePathRequest(BaseModel):
    source: str = Field(min_length=1, max_length=4_000)
    destination: str = Field(min_length=1, max_length=4_000)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    path: str = Field(default="", max_length=4_000)
    case_sensitive: bool = False
    use_regex: bool = False
    whole_word: bool = False
    include_globs: list[str] = Field(default_factory=list, max_length=50)
    exclude_globs: list[str] = Field(default_factory=list, max_length=50)
    max_results: int = Field(default=100, ge=1, le=500)


class SearchResult(BaseModel):
    path: str
    line: int
    preview: str


class CodeSymbol(BaseModel):
    path: str
    name: str
    kind: str
    line: int
    column: int
    signature: str
    container: str = ""


class CodeIndexStatus(BaseModel):
    status: Literal["not_indexed", "idle", "queued", "discovering", "indexing", "ready", "completed", "partial", "cancelled", "failed", "error"]
    workspace_root: str = ""
    indexed_at: str | None = None
    file_count: int = 0
    symbol_count: int = 0
    chunk_count: int = 0
    error: str | None = None
    job_status: str | None = None
    job_id: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    files_discovered: int = 0
    files_processed: int = 0
    files_skipped: int = 0
    error_count: int = 0
    index_version: str | None = None


MemoryAction = Literal["add", "update", "remove"]
MemoryProposalStatus = Literal["pending", "approved", "rejected"]


class MemoryProposalRequest(BaseModel):
    action: MemoryAction
    fact: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=2_000)
    existing_fact: str | None = Field(default=None, max_length=500)


class MemoryProposal(BaseModel):
    proposal_id: str
    workspace_key: str
    action: MemoryAction
    fact: str
    reason: str
    existing_fact: str | None = None
    status: MemoryProposalStatus
    created_at: datetime
    resolved_at: datetime | None = None


class MemoryState(BaseModel):
    content: str
    entries: list[str] = Field(default_factory=list)
    proposals: list[MemoryProposal] = Field(default_factory=list)


class ReplaceRequest(SearchRequest):
    replacement: str = Field(default="", max_length=2_000_000)
    paths: list[str] = Field(default_factory=list, max_length=500)


class ReplaceFileResult(BaseModel):
    path: str
    replacements: int


class ReplaceResponse(BaseModel):
    files: list[ReplaceFileResult]
    total_replacements: int
    checkpoint_id: str | None = None


class RunCodeRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4_000)
    content: str = Field(max_length=2_000_000)


class RunCodeResult(BaseModel):
    status: Literal["success", "error", "timeout"]
    language: str
    exit_code: int | None
    output: str
    duration_ms: float


ChangeType = Literal["create", "modify"]
ChangeStatus = Literal["pending", "approved", "rejected", "applied", "conflict", "undone"]


class ProposedChange(BaseModel):
    change_id: str = Field(default_factory=lambda: uuid4().hex)
    path: str = Field(min_length=1, max_length=4_000)
    change_type: ChangeType
    original_hash: str | None = None
    proposed_hash: str | None = None
    proposed_content: str = Field(max_length=2_000_000)
    explanation: str = Field(default="", max_length=4_000)
    depends_on: list[str] = Field(default_factory=list, max_length=100)
    status: ChangeStatus = "pending"
    validation_errors: list[str] = Field(default_factory=list)
    validation_status: Literal["valid", "invalid"] = "valid"
    additions: int = Field(default=0, ge=0)
    deletions: int = Field(default=0, ge=0)


class ChangeSet(BaseModel):
    change_set_id: str = Field(default_factory=lambda: uuid4().hex)
    task_id: str
    workspace_id: str
    instruction: str
    summary: str
    changes: list[ProposedChange]
    model_used: str
    usage: dict[str, int]
    latency_ms: float
    status: Literal["pending", "applied", "rejected", "conflict", "partial", "undone"] = "pending"
    checkpoint_id: str | None = None
    validation_results: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    modified_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    model_calls: int = Field(default=1, ge=0)
    execution_time_ms: float = Field(default=0, ge=0)
    progress: list[str] = Field(default_factory=list)
    conversation_id: str | None = Field(default=None, max_length=128)
    request_id: str | None = Field(default=None, max_length=128)
    original_file_path: str | None = Field(default=None, max_length=4_000)
    original_document_version: int | None = Field(default=None, ge=0)
    selection_start_line: int | None = Field(default=None, ge=0)
    selection_end_line: int | None = Field(default=None, ge=0)


class TaskIntake(BaseModel):
    allowed_scope: list[str] = Field(default_factory=list, max_length=100)
    base_branch: str | None = Field(default=None, max_length=200)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=30)
    repro_steps: list[str] = Field(default_factory=list, max_length=50)
    logs: str | None = Field(default=None, max_length=50_000)


class EditRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=128)
    workspace_id: str = Field(min_length=1, max_length=128)
    task: str = Field(min_length=1, max_length=20_000)
    current_file: str | None = Field(default=None, max_length=4_000)
    selection: str | None = Field(default=None, max_length=20_000)
    context_refs: list[str] = Field(default_factory=list, max_length=20)
    current_content: str | None = Field(default=None, max_length=2_000_000)
    model_profile: str = Field(default="auto", min_length=1, max_length=64)
    intake: TaskIntake | None = None
    conversation_id: str | None = Field(default=None, max_length=128)
    selection_start_line: int | None = Field(default=None, ge=0)
    selection_end_line: int | None = Field(default=None, ge=0)
    document_version: int | None = Field(default=None, ge=0)
    language_id: str | None = Field(default=None, max_length=128)
    allow_broader_changes: bool = False


class EditorFileContext(BaseModel):
    path: str = Field(min_length=1, max_length=4_000)
    content: str = Field(max_length=2_000_000)
    dirty: bool = False


class ConversationMessage(BaseModel):
    message_id: str = Field(default_factory=lambda: uuid4().hex)
    role: Literal["user", "assistant"]
    content: str = Field(max_length=100_000)
    model: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    latency_ms: float | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Conversation(BaseModel):
    conversation_id: str
    title: str
    workspace_id: str | None = None
    created_at: datetime
    updated_at: datetime
    messages: list[ConversationMessage] = Field(default_factory=list)


class ConversationCreateRequest(BaseModel):
    title: str = Field(default="New conversation", min_length=1, max_length=200)
    workspace_id: str | None = Field(default=None, max_length=128)


class ConversationMessageRequest(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=100_000)
    model: str | None = Field(default=None, max_length=200)
    usage: dict[str, int] = Field(default_factory=dict)
    latency_ms: float | None = None


class ChangeDecisionRequest(BaseModel):
    paths: list[str] = Field(default_factory=list, max_length=100)
    unsaved_paths: list[str] = Field(default_factory=list, max_length=100)
    content_by_path: dict[str, str] = Field(default_factory=dict)
    proposal_id: str | None = Field(default=None, max_length=128)
    workspace_id: str | None = Field(default=None, max_length=128)
    conversation_id: str | None = Field(default=None, max_length=128)


class AgentCommand(BaseModel):
    command: list[str] = Field(min_length=1, max_length=20)
    cwd: str
    timeout_seconds: float = Field(default=30, ge=1, le=60)
    approval_key: str


class AgentCommandResult(BaseModel):
    command: list[str]
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: float
    truncated: bool = False


class PlanItem(BaseModel):
    item: str = Field(min_length=1, max_length=500)
    status: Literal["pending", "in_progress", "done"] = "pending"


class AgentStartRequest(EditRequest):
    conversation_id: str | None = Field(default=None, max_length=128)
    prior_messages: list[ConversationMessageRequest] = Field(default_factory=list, max_length=100)


class AgentAnswerRequest(BaseModel):
    answer: str = Field(min_length=1, max_length=10_000)


class VerificationRequest(BaseModel):
    """A user-approved command used to verify an applied agent change."""

    command: list[str] = Field(min_length=1, max_length=20)
    timeout_seconds: float = Field(default=60, ge=1, le=120)


class AgentTaskResponse(BaseModel):
    task_id: str
    conversation_id: str | None = None
    status: Literal["queued", "running", "waiting_for_provider", "waiting_for_user", "waiting_for_approval", "paused", "pending_plan", "awaiting_user", "pending_command", "pending_approval", "applied", "completed", "rejected", "cancelled", "failed"]
    progress: list[str] = Field(default_factory=list)
    plan: str = ""
    changes: ChangeSet | None = None
    error: str | None = None
    pending_command: AgentCommand | None = None
    command_result: AgentCommandResult | None = None
    checklist: list[PlanItem] = Field(default_factory=list)
    question: str | None = None
    options: list[str] = Field(default_factory=list)
    model_profile: str = "auto"
    model_used: str | None = None
    routing_metadata: dict[str, Any] = Field(default_factory=dict)
    objective: str = ""
    user_constraints: list[str] = Field(default_factory=list)
    current_step: str = ""
    completed_steps: list[str] = Field(default_factory=list)
    pending_steps: list[str] = Field(default_factory=list)
    relevant_files: list[str] = Field(default_factory=list)
    modified_files: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    errors_encountered: list[dict[str, Any]] = Field(default_factory=list)
    previous_attempts: int = 0
    remaining_blockers: list[str] = Field(default_factory=list)
    next_retry_at: float | None = None
    acceptance_record: list[dict[str, str]] = Field(default_factory=list)
    memory_proposals: list[MemoryProposal] = Field(default_factory=list)
    memory_error: str | None = None
    execution_status: Literal["queued", "in_progress", "waiting", "completed", "failed", "cancelled"] = "queued"
    change_status: Literal["not_applicable", "proposed", "applied", "rejected", "partially_applied"] = "not_applicable"
    verification_status: Literal["not_applicable", "pending", "verified", "failed", "stale"] = "not_applicable"
    verification_evidence: list[dict[str, Any]] = Field(default_factory=list)
    context_files_used: list[str] = Field(default_factory=list)
    memory_used: int = 0
    symbols_found: int = 0
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    debug_stage: str = "idle"
    correction_attempt: int = 0
    correction_budget: dict[str, int] = Field(default_factory=dict)
    correction_history: list[dict[str, Any]] = Field(default_factory=list)
    checkpoint_available: bool = False
    verification_command: list[str] = Field(default_factory=list)
    affected_files: list[str] = Field(default_factory=list)
    remaining_failures: list[str] = Field(default_factory=list)


class GitFileStatus(BaseModel):
    index: str
    worktree: str
    path: str
    section: str = "changes"
    conflict: bool = False


class GitStatusResponse(BaseModel):
    is_repository: bool
    branch: str | None = None
    ahead: int = 0
    behind: int = 0
    files: list[GitFileStatus] = Field(default_factory=list)
    staged: list[GitFileStatus] = Field(default_factory=list)
    changes: list[GitFileStatus] = Field(default_factory=list)
    untracked: list[GitFileStatus] = Field(default_factory=list)
    conflicts: list[GitFileStatus] = Field(default_factory=list)


class GitPathsRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=100)


class GitCommitRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2_000)
    amend: bool = False
    signoff: bool = False


class GitBranchRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    checkout: bool = True


class GitRemoteRequest(BaseModel):
    action: Literal["fetch", "pull", "push"]
    remote: str = Field(default="origin", min_length=1, max_length=80)
    branch: str | None = Field(default=None, max_length=200)


class GitCloneRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2_000)
    target_path: str = Field(min_length=1, max_length=2_000)


class GitStashRequest(BaseModel):
    action: Literal["list", "push", "apply", "pop", "drop"] = "list"
    name: str | None = Field(default=None, max_length=200)


class DevelopmentChatRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=128)
    task: str = Field(min_length=1, max_length=20_000)
    mode: DevelopmentMode = "ask"
    workspace_id: str | None = Field(default=None, max_length=128)
    conversation_id: str | None = Field(default=None, max_length=128)
    current_file: str | None = Field(default=None, max_length=4_000)
    current_content: str | None = Field(default=None, max_length=2_000_000)
    selection: str | None = Field(default=None, max_length=20_000)
    context_refs: list[str] = Field(default_factory=list, max_length=20)
    terminal_output: str | None = Field(default=None, max_length=20_000)
    prior_messages: list[ConversationMessageRequest] = Field(default_factory=list, max_length=100)
    model_profile: str = Field(default="auto", min_length=1, max_length=64)


class DevelopmentCapabilities(BaseModel):
    agent_id: str = "A06"
    application: str = "Mantis"
    model_id: str
    modes: dict[str, str]
    read_only_context: bool = True
    autonomous_editing: bool = False
    terminal_execution: bool = False
    provider_health: dict[str, Any] = Field(default_factory=dict)


class DevelopmentHealth(BaseModel):
    status: Literal["ok"] = "ok"
    application: str = "Mantis"
    agent_id: str = "A06"
    model_id: str
    provider: str = "configured"
    runtime_instance_id: str | None = None
    protocol_version: str = "1"
    backend_version: str | None = None
    offline_mode: bool | None = None


class ChatResult(BaseModel):
    task_id: str
    mode: DevelopmentMode
    answer: str
    model_used: str
    context_files: list[str]
    usage: dict[str, int]
    latency_ms: float
    metadata: dict[str, Any] = Field(default_factory=dict)
