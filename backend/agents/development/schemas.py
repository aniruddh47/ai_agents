"""Pydantic contracts for Mantis development requests."""

from typing import Any, Literal

from pydantic import BaseModel, Field


DevelopmentMode = Literal["ask", "plan", "edit", "agent"]


class WorkspaceOpenRequest(BaseModel):
    workspace_path: str = Field(min_length=1, max_length=4_000)
    include_excluded: bool = False


class WorkspaceFile(BaseModel):
    path: str
    kind: Literal["file", "directory"]
    size: int = 0


class WorkspaceResponse(BaseModel):
    workspace_id: str
    name: str
    files: list[WorkspaceFile]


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
    max_results: int = Field(default=100, ge=1, le=500)


class SearchResult(BaseModel):
    path: str
    line: int
    preview: str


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
ChangeStatus = Literal["pending", "approved", "rejected", "applied", "conflict"]


class ProposedChange(BaseModel):
    path: str = Field(min_length=1, max_length=4_000)
    change_type: ChangeType
    original_hash: str | None = None
    proposed_content: str = Field(max_length=2_000_000)
    explanation: str = Field(default="", max_length=4_000)
    status: ChangeStatus = "pending"
    validation_errors: list[str] = Field(default_factory=list)


class ChangeSet(BaseModel):
    task_id: str
    summary: str
    changes: list[ProposedChange]
    model_used: str
    usage: dict[str, int]
    latency_ms: float
    status: Literal["pending", "applied", "rejected", "conflict"] = "pending"
    checkpoint_id: str | None = None


class EditRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=128)
    workspace_id: str = Field(min_length=1, max_length=128)
    task: str = Field(min_length=1, max_length=20_000)
    current_file: str | None = Field(default=None, max_length=4_000)
    selection: str | None = Field(default=None, max_length=20_000)
    context_refs: list[str] = Field(default_factory=list, max_length=20)


class ChangeDecisionRequest(BaseModel):
    paths: list[str] = Field(default_factory=list, max_length=100)


class AgentStartRequest(EditRequest):
    pass


class AgentTaskResponse(BaseModel):
    task_id: str
    status: Literal["pending_approval", "applied", "rejected", "cancelled", "failed"]
    progress: list[str] = Field(default_factory=list)
    plan: str = ""
    changes: ChangeSet | None = None
    error: str | None = None


class GitFileStatus(BaseModel):
    index: str
    worktree: str
    path: str


class GitStatusResponse(BaseModel):
    is_repository: bool
    branch: str | None = None
    files: list[GitFileStatus] = Field(default_factory=list)


class GitPathsRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=100)


class DevelopmentChatRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=128)
    task: str = Field(min_length=1, max_length=20_000)
    mode: DevelopmentMode = "ask"
    workspace_id: str | None = Field(default=None, max_length=128)
    current_file: str | None = Field(default=None, max_length=4_000)
    selection: str | None = Field(default=None, max_length=20_000)
    context_refs: list[str] = Field(default_factory=list, max_length=20)
    terminal_output: str | None = Field(default=None, max_length=20_000)


class DevelopmentCapabilities(BaseModel):
    agent_id: str = "A06"
    application: str = "Mantis"
    model_id: str
    modes: dict[str, str]
    read_only_context: bool = True
    autonomous_editing: bool = False
    terminal_execution: bool = False


class DevelopmentHealth(BaseModel):
    status: Literal["ok"] = "ok"
    application: str = "Mantis"
    agent_id: str = "A06"
    model_id: str


class ChatResult(BaseModel):
    task_id: str
    mode: DevelopmentMode
    answer: str
    model_used: str
    context_files: list[str]
    usage: dict[str, int]
    latency_ms: float
    metadata: dict[str, Any] = Field(default_factory=dict)
