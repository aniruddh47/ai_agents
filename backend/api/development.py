"""Mantis local development API routes."""

import asyncio
import json
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse

from backend.agents.development.config import MODEL_ID
from backend.agents.development.schemas import (
    ChatResult,
    Conversation,
    ConversationCreateRequest,
    ConversationMessage,
    ConversationMessageRequest,
    ChangeDecisionRequest,
    ChangeSet,
    ProposedChange,
    AgentStartRequest,
    AgentTaskResponse,
    AgentAnswerRequest,
    DevelopmentCapabilities,
    DevelopmentChatRequest,
    DevelopmentHealth,
    EditRequest,
    FileContentResponse,
    FilePreviewResponse,
    SaveFileRequest,
    SearchRequest,
    SearchResult,
    ReplaceRequest,
    ReplaceResponse,
    ReplaceFileResult,
    RunCodeRequest,
    RunCodeResult,
    MoveWorkspacePathRequest,
    WorkspacePathRequest,
    GitPathsRequest,
    GitCommitRequest,
    GitBranchRequest,
    GitBranchRenameRequest,
    GitRemoteConfigRequest,
    GitTagRequest,
    GitRevisionRequest,
    GitConflictRequest,
    GitRemoteRequest,
    GitCloneRequest,
    GitStashRequest,
    GitStatusResponse,
    WorkspaceOpenRequest,
    WorkspaceResponse,
    WorkspaceRootsResponse,
    TemplateInfo,
    TemplateCreateRequest,
    TemplateCreateResponse,
    DependencyManifest,
    TodoItem,
    HistoryRecord,
    HistoryRecordRequest,
    CodeIndexStatus,
    CodeSymbol,
    MemoryProposal,
    MemoryProposalRequest,
    MemoryState,
)
from backend.core.exceptions import FrameworkError
from backend.integrations.github import GitHubIntegration, GitHubIntegrationError
from backend.core.schemas import TaskRequest
from backend.services.code_runner import CodeRunnerError
from backend.services.execution_service import ExecutionError
from backend.services.task_service import TaskService
from backend.services.git_service import GitServiceError
from backend.services.workspace_service import WorkspaceError
from backend.services.checkpoint_service import content_hash

try:
    from watchfiles import awatch
except ImportError:  # pragma: no cover - optional only for stripped deployments
    awatch = None

router = APIRouter(prefix="/api/v1/development", tags=["Mantis Development Agent"])


def _raise_http(exc: FrameworkError) -> None:
    code = getattr(exc, "code", "workspace_error")
    error_status = status.HTTP_403_FORBIDDEN if code in {"path_escape", "sensitive_file", "linked_path", "workspace_not_authorized", "workspace_trust_required"} else status.HTTP_404_NOT_FOUND if code in {"unknown_workspace", "not_found"} else status.HTTP_409_CONFLICT if code in {"stale_change", "restore_conflict", "duplicate_approval", "checkpoint_already_restored", "workspace_mismatch"} else status.HTTP_400_BAD_REQUEST
    raise HTTPException(status_code=error_status, detail={"code": code, "message": str(exc)}) from exc


def _model_error_code(exc: Exception, default: str) -> str:
    message = str(exc)
    if "all_approved_models_unavailable" in message:
        return "all_approved_models_unavailable"
    return getattr(exc, "code", default)


@router.get("/health", response_model=DevelopmentHealth)
async def development_health() -> DevelopmentHealth:
    return DevelopmentHealth(model_id=MODEL_ID)


@router.get("/capabilities", response_model=DevelopmentCapabilities)
async def capabilities() -> DevelopmentCapabilities:
    return DevelopmentCapabilities(
        model_id=MODEL_ID,
        modes={"ask": "available", "plan": "available", "edit": "approval_required", "agent": "approval_required"},
    )


@router.get("/workspaces/roots", response_model=WorkspaceRootsResponse)
async def workspace_roots(request: Request) -> WorkspaceRootsResponse:
    roots = request.app.state.workspace_service.list_authorized_roots()
    return WorkspaceRootsResponse(roots=roots, policy_configured=bool(roots))


@router.get("/templates", response_model=list[TemplateInfo])
async def project_templates(request: Request) -> list[TemplateInfo]:
    return [TemplateInfo.model_validate(item) for item in request.app.state.productivity_service.templates()]


@router.post("/workspaces/{workspace_id}/templates/create", response_model=TemplateCreateResponse)
async def create_project_template(workspace_id: str, payload: TemplateCreateRequest, request: Request) -> TemplateCreateResponse:
    try:
        files = request.app.state.productivity_service.create_template(workspace_id, payload.template_id, payload.target_path)
        return TemplateCreateResponse(template_id=payload.template_id, target_path=payload.target_path.replace("\\", "/"), files=files)
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/dependencies", response_model=list[DependencyManifest])
async def workspace_dependencies(workspace_id: str, request: Request) -> list[DependencyManifest]:
    try:
        return [DependencyManifest.model_validate(item) for item in request.app.state.productivity_service.dependencies(workspace_id)]
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/todos", response_model=list[TodoItem])
async def workspace_todos(workspace_id: str, request: Request) -> list[TodoItem]:
    try:
        return [TodoItem.model_validate(item) for item in request.app.state.productivity_service.todos(workspace_id)]
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/history", response_model=list[HistoryRecord])
async def workspace_history(workspace_id: str, request: Request, path: str | None = None) -> list[HistoryRecord]:
    try:
        return [HistoryRecord.model_validate(item) for item in request.app.state.history_service.list(workspace_id, path)]
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/history", response_model=HistoryRecord)
async def record_workspace_history(workspace_id: str, payload: HistoryRecordRequest, request: Request) -> HistoryRecord:
    try:
        return HistoryRecord.model_validate(request.app.state.history_service.record(workspace_id, payload.path, payload.content))
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/history/{version_id}/restore", response_model=HistoryRecord)
async def restore_workspace_history(workspace_id: str, version_id: str, request: Request) -> HistoryRecord:
    try:
        return HistoryRecord.model_validate(request.app.state.history_service.restore(workspace_id, version_id))
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/diagnostics", response_model=list[dict])
async def diagnostics(request: Request) -> list[dict]:
    return request.app.state.diagnostics_service.recent()


@router.post("/git/clone")
async def git_clone(payload: GitCloneRequest, request: Request) -> dict[str, str]:
    try:
        token = None
        if urlparse(payload.url).hostname == "github.com":
            try:
                token = request.app.state.github._token()
            except GitHubIntegrationError:
                token = None
        return {"output": await request.app.state.git_service.clone(payload.url, payload.target_path, auth_token=token)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/open", response_model=WorkspaceResponse)
async def open_workspace(payload: WorkspaceOpenRequest, request: Request) -> WorkspaceResponse:
    service = request.app.state.workspace_service
    try:
        if not service.authorized_roots and not payload.trusted:
            raise WorkspaceError("A workspace trust confirmation is required", code="workspace_trust_required")
        workspace_id, root = service.open_workspace(payload.workspace_path, trusted=payload.trusted)
        try:
            request.app.state.code_index_service.refresh(workspace_id)
        except Exception:
            pass  # Indexing is derived data and must not block opening a workspace.
        return WorkspaceResponse(
            workspace_id=workspace_id,
            name=root.name or root.anchor,
            workspace_path=str(root),
            files=service.list_files(workspace_id, include_excluded=payload.include_excluded),
        )
    except (OSError, WorkspaceError) as exc:
        if isinstance(exc, WorkspaceError):
            _raise_http(exc)
        raise HTTPException(status_code=400, detail={"code": "invalid_workspace", "message": "Workspace could not be opened"}) from exc


@router.get("/workspaces/{workspace_id}/files", response_model=list)
async def workspace_files(workspace_id: str, request: Request, include_excluded: bool = False) -> list:
    try:
        return request.app.state.workspace_service.list_files(workspace_id, include_excluded=include_excluded)
    except WorkspaceError as exc:
        _raise_http(exc)
    return []


@router.get("/workspaces/{workspace_id}/file", response_model=FileContentResponse)
async def read_file(workspace_id: str, path: str, request: Request) -> FileContentResponse:
    try:
        content, size = request.app.state.workspace_service.read_file(workspace_id, path)
        from backend.agents.development.utils import language_for_path

        return FileContentResponse(path=path, content=content, language=language_for_path(path), size=size)
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/preview", response_model=FilePreviewResponse)
async def preview_file(workspace_id: str, path: str, request: Request) -> FilePreviewResponse:
    try:
        return request.app.state.workspace_service.preview_file(workspace_id, path)
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/file", response_model=FileContentResponse)
async def save_file(workspace_id: str, payload: SaveFileRequest, request: Request) -> FileContentResponse:
    try:
        size = request.app.state.workspace_service.save_file(workspace_id, payload.path, payload.content)
        request.app.state.code_index_service.refresh_file(workspace_id, payload.path)
        request.app.state.context_service.invalidate(workspace_id)
        from backend.agents.development.utils import language_for_path

        return FileContentResponse(path=payload.path, content=payload.content, language=language_for_path(payload.path), size=size)
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/file/create", response_model=FileContentResponse)
async def create_file(workspace_id: str, payload: SaveFileRequest, request: Request) -> FileContentResponse:
    try:
        size = request.app.state.workspace_service.create_file(workspace_id, payload.path, payload.content)
        request.app.state.code_index_service.refresh_file(workspace_id, payload.path)
        request.app.state.context_service.invalidate(workspace_id)
        from backend.agents.development.utils import language_for_path

        return FileContentResponse(path=payload.path, content=payload.content, language=language_for_path(payload.path), size=size)
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/folder/create")
async def create_folder(workspace_id: str, payload: WorkspacePathRequest, request: Request) -> dict[str, str]:
    try:
        request.app.state.workspace_service.create_folder(workspace_id, payload.path)
        return {"status": "created", "path": payload.path}
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/rename")
async def rename_path(workspace_id: str, payload: MoveWorkspacePathRequest, request: Request) -> dict[str, str]:
    try:
        new_name = payload.destination.rsplit("/", 1)[-1]
        path = request.app.state.workspace_service.rename(workspace_id, payload.source, new_name)
        request.app.state.code_index_service.remove_path(workspace_id, payload.source)
        request.app.state.code_index_service.refresh(workspace_id)
        request.app.state.context_service.invalidate(workspace_id)
        return {"status": "renamed", "path": path}
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/delete")
async def delete_path(workspace_id: str, payload: WorkspacePathRequest, request: Request) -> dict[str, str]:
    try:
        request.app.state.workspace_service.delete(workspace_id, payload.path)
        request.app.state.code_index_service.remove_path(workspace_id, payload.path)
        request.app.state.context_service.invalidate(workspace_id)
        return {"status": "deleted", "path": payload.path}
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/copy")
async def copy_path(workspace_id: str, payload: MoveWorkspacePathRequest, request: Request) -> dict[str, str]:
    try:
        request.app.state.workspace_service.copy(workspace_id, payload.source, payload.destination)
        request.app.state.code_index_service.refresh(workspace_id)
        return {"status": "copied", "path": payload.destination}
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/move")
async def move_path(workspace_id: str, payload: MoveWorkspacePathRequest, request: Request) -> dict[str, str]:
    try:
        request.app.state.workspace_service.move(workspace_id, payload.source, payload.destination)
        request.app.state.code_index_service.remove_path(workspace_id, payload.source)
        request.app.state.code_index_service.refresh(workspace_id)
        request.app.state.context_service.invalidate(workspace_id)
        return {"status": "moved", "path": payload.destination}
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/status", response_model=GitStatusResponse)
async def git_status(workspace_id: str, request: Request) -> GitStatusResponse:
    try:
        return GitStatusResponse.model_validate(await request.app.state.git_service.status(workspace_id))
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/diff")
async def git_diff(workspace_id: str, request: Request, path: str | None = None, scope: str = "working") -> dict[str, str]:
    try:
        return {"diff": await request.app.state.git_service.diff(workspace_id, path, scope)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/diff-contents")
async def git_diff_contents(workspace_id: str, request: Request, path: str, scope: str = "working") -> dict[str, str]:
    try:
        return await request.app.state.git_service.diff_contents(workspace_id, path, scope)
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/stage")
async def git_stage(workspace_id: str, payload: GitPathsRequest, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.stage(workspace_id, payload.paths)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/unstage")
async def git_unstage(workspace_id: str, payload: GitPathsRequest, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.unstage(workspace_id, payload.paths)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/stage-all")
async def git_stage_all(workspace_id: str, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.stage_all(workspace_id)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/unstage-all")
async def git_unstage_all(workspace_id: str, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.unstage_all(workspace_id)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/discard")
async def git_discard(workspace_id: str, payload: GitPathsRequest, request: Request) -> dict[str, str | None]:
    try:
        checkpoint_id = await request.app.state.git_service.discard(workspace_id, payload.paths)
        return {"output": "Discarded selected changes", "checkpoint_id": checkpoint_id}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/commit")
async def git_commit(workspace_id: str, payload: GitCommitRequest, request: Request) -> dict[str, str]:
    if payload.amend and not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm amending the previous commit explicitly"})
    try:
        return {"output": await request.app.state.git_service.commit(workspace_id, payload.message, amend=payload.amend, signoff=payload.signoff)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/init")
async def git_init(workspace_id: str, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.init(workspace_id)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/branches")
async def git_branches(workspace_id: str, request: Request) -> dict[str, object]:
    try:
        return await request.app.state.git_service.branches(workspace_id)
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/branch/create")
async def git_branch_create(workspace_id: str, payload: GitBranchRequest, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.create_branch(workspace_id, payload.name, checkout=payload.checkout)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/branch/checkout")
async def git_branch_checkout(workspace_id: str, payload: GitBranchRequest, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.checkout(workspace_id, payload.name)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/branch/delete")
async def git_branch_delete(workspace_id: str, payload: GitBranchRequest, request: Request) -> dict[str, str]:
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm branch deletion explicitly"})
    try:
        return {"output": await request.app.state.git_service.delete_branch(workspace_id, payload.name)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/merge")
async def git_merge(workspace_id: str, payload: GitBranchRequest, request: Request) -> dict[str, str]:
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm the merge explicitly"})
    try:
        return {"output": await request.app.state.git_service.merge(workspace_id, payload.name)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/rebase")
async def git_rebase(workspace_id: str, payload: GitBranchRequest, request: Request) -> dict[str, str]:
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm the rebase explicitly"})
    try:
        return {"output": await request.app.state.git_service.rebase(workspace_id, payload.name)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/stash")
async def git_stash(workspace_id: str, payload: GitStashRequest, request: Request) -> list[dict[str, str]] | dict[str, str]:
    if payload.action in {"push", "apply", "pop", "drop"} and not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm this stash operation explicitly"})
    try:
        result = await request.app.state.git_service.stash(workspace_id, payload.action, payload.name)
        return result if isinstance(result, list) else {"output": result}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/remote")
async def git_remote(workspace_id: str, payload: GitRemoteRequest, request: Request) -> dict[str, str]:
    if payload.action in {"pull", "push"} and not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": f"Confirm Git {payload.action} explicitly"})
    try:
        return {"output": await request.app.state.git_service.remote(workspace_id, payload.action, payload.remote, payload.branch)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/upstream")
async def git_upstream(workspace_id: str, payload: GitRemoteRequest, request: Request) -> dict[str, str]:
    if not payload.branch or not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Select a remote branch and confirm upstream configuration"})
    try:
        return {"output": await request.app.state.git_service.set_upstream(workspace_id, payload.remote, payload.branch)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/publish")
async def git_publish_branch(workspace_id: str, payload: GitRemoteRequest, request: Request) -> dict[str, str]:
    if not payload.branch or not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Select a branch and confirm publishing it"})
    try:
        return {"output": await request.app.state.git_service.publish_branch(workspace_id, payload.remote, payload.branch)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/remotes")
async def git_remotes(workspace_id: str, request: Request) -> list[dict[str, str]]:
    try:
        return await request.app.state.git_service.remotes(workspace_id)
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.put("/workspaces/{workspace_id}/git/remotes")
async def git_remote_configure(workspace_id: str, payload: GitRemoteConfigRequest, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.set_remote(workspace_id, payload.name, payload.url)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.patch("/workspaces/{workspace_id}/git/branch/rename")
async def git_branch_rename(workspace_id: str, payload: GitBranchRenameRequest, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.rename_branch(workspace_id, payload.old_name, payload.new_name)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/tags")
async def git_tags(workspace_id: str, request: Request) -> list[dict[str, str]]:
    try:
        return await request.app.state.git_service.tags(workspace_id)
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/tags")
async def git_tag_create(workspace_id: str, payload: GitTagRequest, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.create_tag(workspace_id, payload.name, payload.target, payload.message)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.delete("/workspaces/{workspace_id}/git/tags/{name}")
async def git_tag_delete(workspace_id: str, name: str, request: Request, confirmed: bool = False) -> dict[str, str]:
    if not confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm tag deletion explicitly"})
    try:
        return {"output": await request.app.state.git_service.delete_tag(workspace_id, name)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/revert")
async def git_revert(workspace_id: str, payload: GitRevisionRequest, request: Request) -> dict[str, str]:
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm the revert explicitly"})
    try:
        return {"output": await request.app.state.git_service.revert(workspace_id, payload.commit)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/cherry-pick")
async def git_cherry_pick(workspace_id: str, payload: GitRevisionRequest, request: Request) -> dict[str, str]:
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm the cherry-pick explicitly"})
    try:
        return {"output": await request.app.state.git_service.cherry_pick(workspace_id, payload.commit)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/reset")
async def git_reset(workspace_id: str, payload: GitRevisionRequest, request: Request) -> dict[str, str]:
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm the reset explicitly"})
    try:
        return {"output": await request.app.state.git_service.reset(workspace_id, payload.commit, payload.mode)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/conflict")
async def git_conflict_stages(workspace_id: str, path: str, request: Request) -> dict[str, str | None]:
    try:
        return await request.app.state.git_service.conflict_stages(workspace_id, path)
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/git/conflict/resolve")
async def git_conflict_resolve(workspace_id: str, payload: GitConflictRequest, request: Request) -> dict[str, str]:
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail={"code": "confirmation_required", "message": "Confirm the conflict resolution explicitly"})
    try:
        return {"output": await request.app.state.git_service.resolve_conflict(workspace_id, payload.path, payload.resolution, payload.content)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/history")
async def git_history(workspace_id: str, request: Request) -> list[dict[str, str]]:
    try:
        return await request.app.state.git_service.history(workspace_id)
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    return []


@router.get("/workspaces/{workspace_id}/git/commit/{commit}")
async def git_commit_detail(workspace_id: str, commit: str, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.show_commit(workspace_id, commit)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/git/blame")
async def git_blame(workspace_id: str, path: str, request: Request) -> dict[str, str]:
    try:
        return {"output": await request.app.state.git_service.blame(workspace_id, path)}
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.websocket("/workspaces/{workspace_id}/terminal")
async def terminal(websocket: WebSocket, workspace_id: str, shell: str = "powershell") -> None:
    service = websocket.app.state.terminal_service
    try:
        await service.serve(websocket, workspace_id, shell)
    except WorkspaceError:
        await websocket.close(code=1008, reason="Unknown workspace")
    except WebSocketDisconnect:
        return


@router.post("/workspaces/{workspace_id}/search", response_model=list[SearchResult])
async def search_workspace(workspace_id: str, payload: SearchRequest, request: Request) -> list[SearchResult]:
    try:
        return request.app.state.workspace_service.search(workspace_id, payload)
    except WorkspaceError as exc:
        _raise_http(exc)
    return []


@router.get("/workspaces/{workspace_id}/index", response_model=CodeIndexStatus)
@router.get("/workspaces/{workspace_id}/code-index", response_model=CodeIndexStatus)
async def code_index_status(workspace_id: str, request: Request) -> CodeIndexStatus:
    try:
        return CodeIndexStatus.model_validate(request.app.state.code_index_service.status(workspace_id))
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/index/refresh", response_model=CodeIndexStatus)
@router.post("/workspaces/{workspace_id}/code-index/refresh", response_model=CodeIndexStatus)
async def refresh_code_index(workspace_id: str, request: Request) -> CodeIndexStatus:
    try:
        return CodeIndexStatus.model_validate(request.app.state.code_index_service.refresh(workspace_id))
    except WorkspaceError as exc:
        _raise_http(exc)
    except Exception as exc:
        raise HTTPException(status_code=503, detail={"code": "index_failed", "message": "Workspace index refresh failed"}) from exc


@router.get("/workspaces/{workspace_id}/index/symbols", response_model=list[CodeSymbol])
@router.get("/workspaces/{workspace_id}/symbols", response_model=list[CodeSymbol])
async def code_symbols(workspace_id: str, request: Request, query: str = "", limit: int = 100) -> list[CodeSymbol]:
    try:
        return [CodeSymbol.model_validate(item) for item in request.app.state.code_index_service.symbols(workspace_id, query, limit=max(1, min(limit, 500)))]
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/workspaces/{workspace_id}/memory", response_model=MemoryState)
async def workspace_memory(workspace_id: str, request: Request) -> MemoryState:
    try:
        content, entries = request.app.state.memory_service.read(workspace_id)
        proposals = request.app.state.memory_service.list_proposals(workspace_id)
        return MemoryState(content=content, entries=entries, proposals=proposals)
    except WorkspaceError as exc:
        _raise_http(exc)


@router.post("/workspaces/{workspace_id}/memory/proposals", response_model=MemoryProposal)
async def propose_memory(workspace_id: str, payload: MemoryProposalRequest, request: Request) -> MemoryProposal:
    try:
        return request.app.state.memory_service.propose(workspace_id, payload)
    except WorkspaceError as exc:
        _raise_http(exc)
    except Exception as exc:
        error_code = getattr(exc, "code", "memory_error")
        error_status = 409 if error_code in {"memory_duplicate", "memory_fact_not_found", "memory_proposal_resolved"} else 400
        raise HTTPException(status_code=error_status, detail={"code": error_code, "message": str(exc)}) from exc


@router.post("/workspaces/{workspace_id}/memory/proposals/{proposal_id}/approve", response_model=MemoryProposal)
async def approve_memory(workspace_id: str, proposal_id: str, request: Request) -> MemoryProposal:
    try:
        return request.app.state.memory_service.approve(workspace_id, proposal_id)
    except WorkspaceError as exc:
        _raise_http(exc)
    except Exception as exc:
        raise HTTPException(status_code=409, detail={"code": getattr(exc, "code", "memory_error"), "message": str(exc)}) from exc


@router.post("/workspaces/{workspace_id}/memory/proposals/{proposal_id}/reject", response_model=MemoryProposal)
async def reject_memory(workspace_id: str, proposal_id: str, request: Request) -> MemoryProposal:
    try:
        return request.app.state.memory_service.reject(workspace_id, proposal_id)
    except WorkspaceError as exc:
        _raise_http(exc)
    except Exception as exc:
        raise HTTPException(status_code=409, detail={"code": getattr(exc, "code", "memory_error"), "message": str(exc)}) from exc


@router.post("/workspaces/{workspace_id}/search/replace", response_model=ReplaceResponse)
async def replace_workspace(workspace_id: str, payload: ReplaceRequest, request: Request) -> ReplaceResponse:
    try:
        replacements = request.app.state.workspace_service.replace(workspace_id, payload)
        changes = [
            ProposedChange(
                path=path,
                change_type="modify",
                original_hash=content_hash(original),
                proposed_content=updated,
                explanation=f"Replace {count} occurrence(s) of the search pattern.",
                additions=max(0, len(updated.splitlines()) - len(original.splitlines())),
                deletions=max(0, len(original.splitlines()) - len(updated.splitlines())),
            )
            for path, original, updated, count in replacements
        ]
        checkpoint_id = None
        if changes:
            checkpoint = request.app.state.checkpoint_service.apply(workspace_id, changes, task_id="global-search-replace")
            checkpoint_id = checkpoint.checkpoint_id
        return ReplaceResponse(
            files=[ReplaceFileResult(path=path, replacements=count) for path, _, _, count in replacements],
            total_replacements=sum(item[3] for item in replacements),
            checkpoint_id=checkpoint_id,
        )
    except WorkspaceError as exc:
        _raise_http(exc)
    return ReplaceResponse(files=[], total_replacements=0)


@router.websocket("/workspaces/{workspace_id}/watch")
async def watch_workspace(websocket: WebSocket, workspace_id: str) -> None:
    if awatch is None:
        await websocket.close(code=1011, reason="Workspace watching is unavailable")
        return
    try:
        root = websocket.app.state.workspace_service.root_for(workspace_id)
        await websocket.accept(subprotocol=websocket.scope.get("mantis.auth_subprotocol"))
        watcher = awatch(str(root), recursive=True)
        watch_task = asyncio.create_task(watcher.__anext__())
        receive_task = asyncio.create_task(websocket.receive())
        while True:
            done, _ = await asyncio.wait({watch_task, receive_task}, return_when=asyncio.FIRST_COMPLETED)
            if receive_task in done:
                message = receive_task.result()
                if message.get("type") == "websocket.disconnect":
                    break
                receive_task = asyncio.create_task(websocket.receive())
            if watch_task in done:
                try:
                    changes = watch_task.result()
                except StopAsyncIteration:
                    break
                watch_task = asyncio.create_task(watcher.__anext__())
                paths: list[str] = []
                for _, raw_path in changes:
                    path = Path(raw_path)
                    try:
                        relative = path.relative_to(root)
                    except ValueError:
                        continue
                    if any(part in websocket.app.state.workspace_service.ignored_directories for part in relative.parts):
                        continue
                    if websocket.app.state.workspace_service._is_sensitive(path):
                        continue
                    paths.append(relative.as_posix())
                if paths:
                    websocket.app.state.context_service.invalidate(workspace_id)
                    await websocket.send_json({"type": "changes", "paths": sorted(set(paths))})
    except asyncio.CancelledError:
        raise
    except WorkspaceError:
        await websocket.close(code=1008, reason="Unknown workspace")
    except WebSocketDisconnect:
        return
    finally:
        pending_tasks = [task for task in (locals().get("watch_task"), locals().get("receive_task")) if task is not None and not task.done()]
        for task in pending_tasks:
            task.cancel()
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        for task in (locals().get("watch_task"), locals().get("receive_task")):
            if task is not None and not task.done():
                task.cancel()
        watcher = locals().get("watcher")
        if watcher is not None:
            await watcher.aclose()


@router.get("/workspaces/{workspace_id}/lsp/status")
async def lsp_status(workspace_id: str, request: Request, language: str = "python") -> dict[str, object]:
    try:
        request.app.state.workspace_service.root_for(workspace_id)
    except WorkspaceError as exc:
        _raise_http(exc)
    return request.app.state.lsp_service.status(language)


@router.websocket("/workspaces/{workspace_id}/lsp")
async def lsp_bridge(websocket: WebSocket, workspace_id: str, language: str = "python") -> None:
    try:
        await websocket.app.state.lsp_service.bridge(websocket, workspace_id, language)
    except WorkspaceError:
        await websocket.close(code=1008, reason="Unknown workspace")
    except WebSocketDisconnect:
        return


@router.post("/workspaces/{workspace_id}/run", response_model=RunCodeResult)
async def run_code(workspace_id: str, payload: RunCodeRequest, request: Request) -> RunCodeResult:
    try:
        result = await request.app.state.code_runner.run(workspace_id, payload.path, payload.content)
        return RunCodeResult.model_validate(result)
    except (WorkspaceError, CodeRunnerError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.websocket("/workspaces/{workspace_id}/run/stream")
async def stream_run(websocket: WebSocket, workspace_id: str) -> None:
    try:
        await websocket.app.state.execution_service.stream(websocket, workspace_id)
    except (WorkspaceError, ExecutionError):
        await websocket.close(code=1008, reason="Execution request was rejected")
    except WebSocketDisconnect:
        return


@router.get("/workspaces/{workspace_id}/tasks")
async def list_tasks(workspace_id: str, request: Request) -> list[dict[str, object]]:
    try:
        return request.app.state.task_service.list(workspace_id)
    except WorkspaceError as exc:
        _raise_http(exc)
    return []


@router.websocket("/workspaces/{workspace_id}/tasks/run")
async def run_task(websocket: WebSocket, workspace_id: str) -> None:
    try:
        await websocket.app.state.execution_service.stream(websocket, workspace_id)
    except (WorkspaceError, ExecutionError):
        await websocket.close(code=1008, reason="Task execution was rejected")
    except WebSocketDisconnect:
        return


@router.get("/conversations", response_model=list[Conversation])
async def list_conversations(request: Request, workspace_id: str | None = None) -> list[Conversation]:
    if workspace_id:
        try:
            request.app.state.workspace_service.root_for(workspace_id)
        except WorkspaceError as exc:
            _raise_http(exc)
    return request.app.state.conversation_service.list(workspace_id)


@router.post("/conversations", response_model=Conversation)
async def create_conversation(payload: ConversationCreateRequest, request: Request) -> Conversation:
    if payload.workspace_id:
        try:
            request.app.state.workspace_service.root_for(payload.workspace_id)
        except WorkspaceError as exc:
            _raise_http(exc)
    return request.app.state.conversation_service.create(payload.title, payload.workspace_id)


@router.get("/conversations/{conversation_id}", response_model=Conversation)
async def get_conversation(conversation_id: str, request: Request) -> Conversation:
    try:
        return request.app.state.conversation_service.get(conversation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "unknown_conversation", "message": "Conversation was not found"}) from exc


@router.patch("/conversations/{conversation_id}", response_model=Conversation)
async def rename_conversation(conversation_id: str, payload: ConversationCreateRequest, request: Request) -> Conversation:
    try:
        return request.app.state.conversation_service.rename(conversation_id, payload.title)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "unknown_conversation", "message": "Conversation was not found"}) from exc


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str, request: Request) -> dict[str, str]:
    try:
        request.app.state.conversation_service.delete(conversation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "unknown_conversation", "message": "Conversation was not found"}) from exc
    return {"status": "deleted", "conversation_id": conversation_id}


@router.post("/conversations/{conversation_id}/clear", response_model=Conversation)
async def clear_conversation(conversation_id: str, request: Request) -> Conversation:
    try:
        return request.app.state.conversation_service.clear(conversation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "unknown_conversation", "message": "Conversation was not found"}) from exc


@router.post("/conversations/{conversation_id}/messages", response_model=Conversation)
async def append_conversation_message(conversation_id: str, payload: ConversationMessageRequest, request: Request) -> Conversation:
    try:
        return request.app.state.conversation_service.append(conversation_id, ConversationMessage.model_validate(payload.model_dump()))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "unknown_conversation", "message": "Conversation was not found"}) from exc


@router.post("/chat", response_model=ChatResult)
async def chat(payload: DevelopmentChatRequest, request: Request) -> ChatResult:
    if payload.mode in {"edit", "agent"}:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail={"code": "mode_not_available", "message": "Use the approval-based Edit or Agent workflow endpoint for this mode."},
        )
    selector = getattr(request.app.state.intent_router.gateway, "select_profile", None)
    if callable(selector):
        try:
            selector(payload.model_profile)
        except FrameworkError as exc:
            _raise_http(exc)
    decision = await request.app.state.intent_router.classify(
        payload.task, [message.model_dump() for message in payload.prior_messages[-6:]], profile=payload.model_profile
    )
    if decision.intent == "chat":
        return ChatResult(
            task_id=payload.task_id, mode=payload.mode,
            answer="You’re welcome — I’m ready to help with your project.", model_used=MODEL_ID,
            context_files=[], usage={}, latency_ms=0, metadata={"intent": decision.intent, "model_profile": payload.model_profile},
        )
    if decision.intent == "ambiguous":
        return ChatResult(
            task_id=payload.task_id, mode=payload.mode,
            answer=decision.question or "Could you clarify what you want to do?", model_used=MODEL_ID,
            context_files=[], usage={}, latency_ms=0,
            metadata={"intent": decision.intent, "options": decision.options, "model_profile": payload.model_profile},
        )
    if decision.intent in {"small_edit", "multi_step_task"} and payload.mode == "ask":
        return ChatResult(
            task_id=payload.task_id, mode=payload.mode,
            answer="Open a project folder and I can read the relevant files, prepare the code changes, show you the diff, and apply them only after you approve. I can still draft standalone code here without a workspace.",
            model_used=MODEL_ID, context_files=[], usage={}, latency_ms=0,
            metadata={"intent": decision.intent, "permission": "workspace_required", "model_profile": payload.model_profile},
        )
    try:
        context, context_files = request.app.state.context_service.build_context(
            payload.workspace_id,
            current_file=payload.current_file,
            selection=payload.selection,
            context_refs=payload.context_refs,
            terminal_output=payload.terminal_output,
            query=payload.task,
        )
    except WorkspaceError as exc:
        _raise_http(exc)
        raise AssertionError("unreachable")
    if decision.intent == "question" and payload.workspace_id:
        readonly = await request.app.state.agent_service.loop.run(
            task_id=payload.task_id,
            workspace_id=payload.workspace_id,
            task=payload.task,
            context=context,
            progress=["Understanding request", "Reading relevant files"],
            is_cancelled=lambda: False,
            allow_edits=False,
            profile=payload.model_profile,
        )
        return ChatResult(
            task_id=payload.task_id,
            mode=payload.mode,
            answer=readonly.summary,
            model_used=readonly.model_used or MODEL_ID,
            context_files=context_files,
            usage=readonly.usage or {},
            latency_ms=readonly.latency_ms,
            metadata={"intent": decision.intent, "tool_calls": readonly.tool_calls, "model_calls": readonly.model_calls, "model_profile": payload.model_profile},
        )
    agent = request.app.state.development_agent
    result = await agent.execute(
        TaskRequest(
            task_id=payload.task_id,
            agent_id="A06",
            task=payload.task,
            input_data={
                "mode": payload.mode,
                "context": context,
                "context_files": context_files,
                "prior_messages": [message.model_dump() for message in payload.prior_messages[-20:]],
            },
            context={"application": "Mantis"},
            priority="normal",
            model_profile=payload.model_profile,
        )
    )
    if result.status == "error":
        raise HTTPException(status_code=503, detail=result.model_dump())
    data = result.result
    return ChatResult(
        task_id=payload.task_id,
        mode=payload.mode,
        answer=data["answer"],
        model_used=result.model_used or MODEL_ID,
        context_files=context_files,
        usage=data["usage"],
        latency_ms=data["latency_ms"],
        metadata={"intent": decision.intent, "model_profile": payload.model_profile},
    )


@router.post("/edit/propose", response_model=ChangeSet)
async def propose_edit(payload: EditRequest, request: Request) -> ChangeSet:
    try:
        decision = await request.app.state.intent_router.classify(payload.task, use_model=False, profile=payload.model_profile)
        if decision.intent != "small_edit":
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "no_edit_requested" if decision.intent == "chat" else "edit_needs_clarification",
                    "message": decision.question or "Describe a concrete code change before opening Edit Mode.",
                    "intent": decision.intent,
                },
            )
        context, _ = request.app.state.context_service.build_context(
            payload.workspace_id,
            current_file=payload.current_file,
            current_content=payload.current_content,
            selection=payload.selection,
            context_refs=payload.context_refs,
        )
        # Edit Mode uses the same bounded search/replace tool as Agent Mode. The
        # older structured-content path remains a compatibility fallback for
        # providers that do not return tool calls for this request.
        staged = await request.app.state.agent_service.loop.run(
            task_id=payload.task_id,
            workspace_id=payload.workspace_id,
            task=payload.task,
            context=context,
            progress=["Understanding request", "Reading relevant files"],
            is_cancelled=lambda: False,
            allow_edits=True,
            profile=payload.model_profile,
        )
        if staged.change_set:
            request.app.state.edit_service.proposals[payload.task_id] = staged.change_set
            request.app.state.edit_service.workspace_for_task[payload.task_id] = payload.workspace_id
            return staged.change_set
        return await request.app.state.edit_service.propose(payload.task_id, payload.workspace_id, payload.task, context)
    except WorkspaceError as exc:
        _raise_http(exc)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail={"code": _model_error_code(exc, "edit_proposal_failed"), "message": str(exc)}) from exc


@router.post("/edit/{task_id}/apply", response_model=ChangeSet)
async def apply_edit(task_id: str, payload: ChangeDecisionRequest, request: Request) -> ChangeSet:
    proposal = request.app.state.edit_service.proposals.get(task_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail={"code": "unknown_task", "message": "Edit proposal was not found"})
    if proposal.status in {"applied", "rejected", "conflict"}:
        raise HTTPException(status_code=409, detail={"code": "duplicate_approval", "message": "This change set is no longer awaiting approval"})
    selected = [change for change in proposal.changes if change.status == "pending" and (not payload.paths or change.path in payload.paths)]
    if not selected:
        raise HTTPException(status_code=400, detail={"code": "no_changes", "message": "No proposed changes were selected"})
    unsaved = {path.replace("\\", "/") for path in payload.unsaved_paths}
    blocked_unsaved = [change.path for change in selected if change.path in unsaved]
    if blocked_unsaved:
        raise HTTPException(status_code=409, detail={"code": "unsaved_changes", "message": f"Save or discard unsaved editor changes before applying: {', '.join(blocked_unsaved)}"})
    invalid = [change.path for change in selected if change.validation_errors]
    if invalid:
        raise HTTPException(status_code=409, detail={"code": "invalid_changes", "message": f"Changes require correction: {', '.join(invalid)}"})
    try:
        checkpoint = request.app.state.checkpoint_service.apply(
            _workspace_id_for_proposal(request, task_id),
            selected,
            checkpoint_id=proposal.checkpoint_id,
            task_id=task_id,
        )
    except WorkspaceError as exc:
        _raise_http(exc)
    for change in selected:
        change.status = "applied"
    terminal = all(change.status in {"applied", "rejected"} for change in proposal.changes)
    proposal.status = "applied" if terminal and all(change.status == "applied" for change in proposal.changes) else "partial" if terminal else "pending"
    proposal.checkpoint_id = checkpoint.checkpoint_id
    return proposal


def _workspace_id_for_proposal(request: Request, task_id: str) -> str:
    workspace_id = getattr(request.app.state.edit_service, "workspace_for_task", {}).get(task_id)
    if not workspace_id:
        raise HTTPException(status_code=409, detail={"code": "missing_workspace", "message": "Edit workspace is no longer available"})
    return workspace_id


@router.post("/edit/{task_id}/reject", response_model=ChangeSet)
async def reject_edit(task_id: str, payload: ChangeDecisionRequest, request: Request) -> ChangeSet:
    proposal = request.app.state.edit_service.proposals.get(task_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail={"code": "unknown_task", "message": "Edit proposal was not found"})
    if proposal.status in {"rejected", "conflict"}:
        raise HTTPException(status_code=409, detail={"code": "change_set_closed", "message": "This change set is no longer awaiting a decision"})
    selected = [change for change in proposal.changes if change.status == "pending" and (not payload.paths or change.path in payload.paths)]
    if not selected:
        raise HTTPException(status_code=400, detail={"code": "no_changes", "message": "No pending changes were selected"})
    for change in selected:
        change.status = "rejected"
    if all(change.status == "rejected" for change in proposal.changes):
        proposal.status = "rejected"
    elif all(change.status in {"applied", "rejected"} for change in proposal.changes):
        proposal.status = "partial"
    return proposal


@router.post("/edit/{task_id}/undo", response_model=dict)
async def undo_edit(task_id: str, request: Request) -> dict[str, str]:
    proposal = request.app.state.edit_service.proposals.get(task_id)
    if proposal is None or not proposal.checkpoint_id:
        raise HTTPException(status_code=404, detail={"code": "unknown_checkpoint", "message": "No applied checkpoint exists for this task"})
    try:
        request.app.state.checkpoint_service.undo(proposal.checkpoint_id)
    except WorkspaceError as exc:
        _raise_http(exc)
    proposal.status = "rejected"
    for change in proposal.changes:
        if change.status == "applied":
            change.status = "rejected"
    return {"status": "undone", "task_id": task_id}


@router.post("/agent/start", response_model=AgentTaskResponse)
async def start_agent(payload: AgentStartRequest, request: Request) -> AgentTaskResponse:
    try:
        context, _ = request.app.state.context_service.build_context(
            payload.workspace_id,
            current_file=payload.current_file,
            selection=payload.selection,
            context_refs=payload.context_refs,
        )
        decision = await request.app.state.intent_router.classify(payload.task, profile=payload.model_profile)
        return await request.app.state.agent_service.start(payload.task_id, payload.workspace_id, payload.task, context, decision, payload.model_profile)
    except WorkspaceError as exc:
        _raise_http(exc)
    except FrameworkError as exc:
        _raise_http(exc)
    except Exception as exc:
        raise HTTPException(status_code=502, detail={"code": _model_error_code(exc, "agent_failed"), "message": str(exc)}) from exc


@router.get("/agent/{task_id}", response_model=AgentTaskResponse)
async def get_agent(task_id: str, request: Request) -> AgentTaskResponse:
    result = request.app.state.agent_service.get(task_id)
    if result is None:
        raise HTTPException(status_code=404, detail={"code": "unknown_task", "message": "Agent task was not found"})
    return result


@router.post("/agent/{task_id}/cancel", response_model=AgentTaskResponse)
async def cancel_agent(task_id: str, request: Request) -> AgentTaskResponse:
    return request.app.state.agent_service.cancel(task_id)


@router.post("/agent/{task_id}/plan/approve", response_model=AgentTaskResponse)
async def approve_agent_plan(task_id: str, request: Request) -> AgentTaskResponse:
    try:
        return await request.app.state.agent_service.approve_plan(task_id)
    except FrameworkError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/agent/{task_id}/answer", response_model=AgentTaskResponse)
async def answer_agent(task_id: str, payload: AgentAnswerRequest, request: Request) -> AgentTaskResponse:
    try:
        return await request.app.state.agent_service.answer(task_id, payload.answer)
    except FrameworkError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/agent/{task_id}/approve", response_model=AgentTaskResponse)
async def approve_agent(task_id: str, payload: ChangeDecisionRequest, request: Request) -> AgentTaskResponse:
    state = request.app.state.agent_service.tasks.get(task_id)
    if not state or state.get("status") != "pending_approval":
        raise HTTPException(status_code=409, detail={"code": "agent_not_awaiting_approval", "message": "Agent task is not awaiting approval"})
    proposal = state["change_set"]
    selected = [change for change in proposal.changes if change.status == "pending" and (not payload.paths or change.path in payload.paths)]
    if not selected:
        raise HTTPException(status_code=400, detail={"code": "no_changes", "message": "No pending changes were selected"})
    if any(path not in {change.path for change in selected} for path in payload.content_by_path):
        raise HTTPException(status_code=400, detail={"code": "invalid_change_content", "message": "Edited content was supplied for an unselected change"})
    if payload.unsaved_paths:
        unsaved = {path.replace("\\", "/") for path in payload.unsaved_paths}
        blocked = [change.path for change in selected if change.path in unsaved]
        if blocked:
            raise HTTPException(status_code=409, detail={"code": "unsaved_changes", "message": f"Save or discard unsaved editor changes first: {', '.join(blocked)}"})
    candidates = [
        change.model_copy(update={"proposed_content": payload.content_by_path[change.path]})
        if change.path in payload.content_by_path else change.model_copy()
        for change in selected
    ]
    validated, _ = request.app.state.edit_service._validate_changes(state["workspace_id"], candidates)
    invalid = [change.path for change in validated if change.validation_errors]
    if invalid:
        raise HTTPException(status_code=409, detail={"code": "invalid_changes", "message": f"Changes require correction: {', '.join(invalid)}"})
    for original, candidate in zip(selected, validated):
        original.proposed_content = candidate.proposed_content
        original.original_hash = candidate.original_hash
        original.additions = candidate.additions
        original.deletions = candidate.deletions
        original.validation_errors = candidate.validation_errors
        original.validation_status = candidate.validation_status
    invalid = [change.path for change in selected if change.validation_errors]
    if invalid:
        raise HTTPException(status_code=409, detail={"code": "invalid_changes", "message": f"Changes require correction: {', '.join(invalid)}"})
    try:
        checkpoint = request.app.state.checkpoint_service.apply(
            state["workspace_id"], selected, checkpoint_id=proposal.checkpoint_id, task_id=task_id
        )
    except WorkspaceError as exc:
        _raise_http(exc)
    for change in selected:
        change.status = "applied"
    pending = any(change.status == "pending" for change in proposal.changes)
    proposal.status = "pending" if pending else "applied"
    proposal.checkpoint_id = checkpoint.checkpoint_id
    state["status"] = "pending_approval" if pending else "applied"
    state["progress"] = [*state.get("progress", []), "Applying approved changes"]
    if not pending:
        state["progress"].append("Completed")
    return request.app.state.agent_service._response(task_id)


@router.post("/agent/{task_id}/reject", response_model=AgentTaskResponse)
async def reject_agent(task_id: str, payload: ChangeDecisionRequest, request: Request) -> AgentTaskResponse:
    state = request.app.state.agent_service.tasks.get(task_id)
    if not state or state.get("status") != "pending_approval":
        raise HTTPException(status_code=409, detail={"code": "agent_not_awaiting_approval", "message": "Agent task is not awaiting approval"})
    proposal = state["change_set"]
    selected = [change for change in proposal.changes if change.status == "pending" and (not payload.paths or change.path in payload.paths)]
    if not selected:
        raise HTTPException(status_code=400, detail={"code": "no_changes", "message": "No pending changes were selected"})
    for change in selected:
        change.status = "rejected"
    remaining = any(change.status == "pending" for change in proposal.changes)
    proposal.status = "pending" if remaining else "partial" if any(change.status == "applied" for change in proposal.changes) else "rejected"
    state["status"] = "pending_approval" if remaining else "rejected"
    state["progress"] = [*state.get("progress", []), "Changes rejected"]
    return request.app.state.agent_service._response(task_id)


@router.post("/agent/{task_id}/undo", response_model=AgentTaskResponse)
async def undo_agent(task_id: str, request: Request) -> AgentTaskResponse:
    state = request.app.state.agent_service.tasks.get(task_id)
    proposal = state.get("change_set") if state else None
    if not state or not proposal or not proposal.checkpoint_id:
        raise HTTPException(status_code=404, detail={"code": "unknown_checkpoint", "message": "No applied checkpoint exists for this agent task"})
    try:
        request.app.state.checkpoint_service.undo(proposal.checkpoint_id)
    except WorkspaceError as exc:
        _raise_http(exc)
    for change in proposal.changes:
        if change.status == "applied":
            change.status = "pending"
    proposal.status = "pending" if any(change.status == "pending" for change in proposal.changes) else "rejected"
    proposal.checkpoint_id = None
    state["status"] = "pending_approval" if proposal.status == "pending" else "rejected"
    state["progress"] = [*state.get("progress", []), "AI checkpoint restored"]
    return request.app.state.agent_service._response(task_id)


@router.post("/agent/{task_id}/command/approve", response_model=AgentTaskResponse)
async def approve_agent_command(task_id: str, request: Request) -> AgentTaskResponse:
    try:
        return await request.app.state.agent_service.approve_command(task_id)
    except FrameworkError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/agent/{task_id}/command/reject", response_model=AgentTaskResponse)
async def reject_agent_command(task_id: str, request: Request) -> AgentTaskResponse:
    try:
        return request.app.state.agent_service.reject_command(task_id)
    except FrameworkError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/agent/{task_id}/events")
async def agent_events(task_id: str, request: Request) -> StreamingResponse:
    if request.app.state.agent_service.get(task_id) is None:
        raise HTTPException(status_code=404, detail={"code": "unknown_task", "message": "Agent task was not found"})

    async def stream():
        while True:
            result = request.app.state.agent_service.get(task_id)
            if result is None:
                break
            yield f"data: {json.dumps(result.model_dump(), default=str)}\n\n"
            if result.status not in {"running", "pending_command"}:
                break
            await asyncio.sleep(0.25)

    return StreamingResponse(stream(), media_type="text/event-stream")

