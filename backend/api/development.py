"""Mantis local development API routes."""

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect, status

from backend.agents.development.config import MODEL_ID
from backend.agents.development.schemas import (
    ChatResult,
    ChangeDecisionRequest,
    ChangeSet,
    AgentStartRequest,
    AgentTaskResponse,
    DevelopmentCapabilities,
    DevelopmentChatRequest,
    DevelopmentHealth,
    EditRequest,
    FileContentResponse,
    FilePreviewResponse,
    SaveFileRequest,
    SearchRequest,
    SearchResult,
    RunCodeRequest,
    RunCodeResult,
    MoveWorkspacePathRequest,
    WorkspacePathRequest,
    GitPathsRequest,
    GitStatusResponse,
    WorkspaceOpenRequest,
    WorkspaceResponse,
)
from backend.core.exceptions import FrameworkError
from backend.core.schemas import TaskRequest
from backend.services.code_runner import CodeRunnerError
from backend.services.git_service import GitServiceError
from backend.services.workspace_service import WorkspaceError

router = APIRouter(prefix="/api/v1/development", tags=["Mantis Development Agent"])


def _raise_http(exc: FrameworkError) -> None:
    code = getattr(exc, "code", "workspace_error")
    error_status = status.HTTP_403_FORBIDDEN if code in {"path_escape", "sensitive_file"} else status.HTTP_404_NOT_FOUND if code in {"unknown_workspace", "not_found"} else status.HTTP_400_BAD_REQUEST
    raise HTTPException(status_code=error_status, detail={"code": code, "message": str(exc)}) from exc


@router.get("/health", response_model=DevelopmentHealth)
async def development_health() -> DevelopmentHealth:
    return DevelopmentHealth(model_id=MODEL_ID)


@router.get("/capabilities", response_model=DevelopmentCapabilities)
async def capabilities() -> DevelopmentCapabilities:
    return DevelopmentCapabilities(
        model_id=MODEL_ID,
        modes={"ask": "available", "plan": "available", "edit": "upcoming", "agent": "upcoming"},
    )


@router.post("/workspaces/open", response_model=WorkspaceResponse)
async def open_workspace(payload: WorkspaceOpenRequest, request: Request) -> WorkspaceResponse:
    service = request.app.state.workspace_service
    try:
        workspace_id, root = service.open_workspace(payload.workspace_path)
        return WorkspaceResponse(
            workspace_id=workspace_id,
            name=root.name or root.anchor,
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
        from backend.agents.development.utils import language_for_path

        return FileContentResponse(path=payload.path, content=payload.content, language=language_for_path(payload.path), size=size)
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/file/create", response_model=FileContentResponse)
async def create_file(workspace_id: str, payload: SaveFileRequest, request: Request) -> FileContentResponse:
    try:
        size = request.app.state.workspace_service.create_file(workspace_id, payload.path, payload.content)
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
        return {"status": "renamed", "path": path}
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/delete")
async def delete_path(workspace_id: str, payload: WorkspacePathRequest, request: Request) -> dict[str, str]:
    try:
        request.app.state.workspace_service.delete(workspace_id, payload.path)
        return {"status": "deleted", "path": payload.path}
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/copy")
async def copy_path(workspace_id: str, payload: MoveWorkspacePathRequest, request: Request) -> dict[str, str]:
    try:
        request.app.state.workspace_service.copy(workspace_id, payload.source, payload.destination)
        return {"status": "copied", "path": payload.destination}
    except WorkspaceError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/workspaces/{workspace_id}/move")
async def move_path(workspace_id: str, payload: MoveWorkspacePathRequest, request: Request) -> dict[str, str]:
    try:
        request.app.state.workspace_service.move(workspace_id, payload.source, payload.destination)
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
async def git_diff(workspace_id: str, request: Request, path: str | None = None) -> dict[str, str]:
    try:
        return {"diff": await request.app.state.git_service.diff(workspace_id, path)}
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


@router.get("/workspaces/{workspace_id}/git/history")
async def git_history(workspace_id: str, request: Request) -> list[dict[str, str]]:
    try:
        return await request.app.state.git_service.history(workspace_id)
    except (WorkspaceError, GitServiceError) as exc:
        _raise_http(exc)
    return []


@router.websocket("/workspaces/{workspace_id}/terminal")
async def terminal(websocket: WebSocket, workspace_id: str) -> None:
    service = websocket.app.state.terminal_service
    try:
        await service.serve(websocket, workspace_id)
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


@router.post("/workspaces/{workspace_id}/run", response_model=RunCodeResult)
async def run_code(workspace_id: str, payload: RunCodeRequest, request: Request) -> RunCodeResult:
    try:
        result = await request.app.state.code_runner.run(workspace_id, payload.path, payload.content)
        return RunCodeResult.model_validate(result)
    except (WorkspaceError, CodeRunnerError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/chat", response_model=ChatResult)
async def chat(payload: DevelopmentChatRequest, request: Request) -> ChatResult:
    if payload.mode in {"edit", "agent"}:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail={"code": "mode_not_available", "message": "Use the approval-based Edit or Agent workflow endpoint for this mode."},
        )
    try:
        context, context_files = request.app.state.context_service.build_context(
            payload.workspace_id,
            current_file=payload.current_file,
            selection=payload.selection,
            context_refs=payload.context_refs,
            terminal_output=payload.terminal_output,
        )
    except WorkspaceError as exc:
        _raise_http(exc)
        raise AssertionError("unreachable")
    agent = request.app.state.development_agent
    result = await agent.execute(
        TaskRequest(
            task_id=payload.task_id,
            agent_id="A06",
            task=payload.task,
            input_data={"mode": payload.mode, "context": context, "context_files": context_files},
            context={"application": "Mantis"},
            priority="normal",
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
    )


@router.post("/edit/propose", response_model=ChangeSet)
async def propose_edit(payload: EditRequest, request: Request) -> ChangeSet:
    try:
        context, _ = request.app.state.context_service.build_context(
            payload.workspace_id,
            current_file=payload.current_file,
            selection=payload.selection,
            context_refs=payload.context_refs,
        )
        return await request.app.state.edit_service.propose(payload.task_id, payload.workspace_id, payload.task, context)
    except WorkspaceError as exc:
        _raise_http(exc)
    except Exception as exc:
        raise HTTPException(status_code=502, detail={"code": getattr(exc, "code", "edit_proposal_failed"), "message": str(exc)}) from exc


@router.post("/edit/{task_id}/apply", response_model=ChangeSet)
async def apply_edit(task_id: str, payload: ChangeDecisionRequest, request: Request) -> ChangeSet:
    proposal = request.app.state.edit_service.proposals.get(task_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail={"code": "unknown_task", "message": "Edit proposal was not found"})
    selected = [change for change in proposal.changes if not payload.paths or change.path in payload.paths]
    if not selected:
        raise HTTPException(status_code=400, detail={"code": "no_changes", "message": "No proposed changes were selected"})
    invalid = [change.path for change in selected if change.validation_errors]
    if invalid:
        raise HTTPException(status_code=409, detail={"code": "invalid_changes", "message": f"Changes require correction: {', '.join(invalid)}"})
    try:
        checkpoint = request.app.state.checkpoint_service.apply(_workspace_id_for_proposal(request, task_id), selected)
    except WorkspaceError as exc:
        _raise_http(exc)
    for change in selected:
        change.status = "applied"
    proposal.status = "applied" if all(change.status == "applied" for change in proposal.changes) else "pending"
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
    selected = [change for change in proposal.changes if not payload.paths or change.path in payload.paths]
    for change in selected:
        change.status = "rejected"
    if all(change.status == "rejected" for change in proposal.changes):
        proposal.status = "rejected"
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
        return await request.app.state.agent_service.start(payload.task_id, payload.workspace_id, payload.task, context)
    except WorkspaceError as exc:
        _raise_http(exc)
    except Exception as exc:
        raise HTTPException(status_code=502, detail={"code": getattr(exc, "code", "agent_failed"), "message": str(exc)}) from exc


@router.post("/agent/{task_id}/cancel", response_model=AgentTaskResponse)
async def cancel_agent(task_id: str, request: Request) -> AgentTaskResponse:
    return request.app.state.agent_service.cancel(task_id)


@router.post("/agent/{task_id}/approve", response_model=AgentTaskResponse)
async def approve_agent(task_id: str, payload: ChangeDecisionRequest, request: Request) -> AgentTaskResponse:
    state = request.app.state.agent_service.tasks.get(task_id)
    if not state or state.get("status") != "pending_approval":
        raise HTTPException(status_code=409, detail={"code": "agent_not_awaiting_approval", "message": "Agent task is not awaiting approval"})
    proposal = state["change_set"]
    selected = [change for change in proposal.changes if not payload.paths or change.path in payload.paths]
    invalid = [change.path for change in selected if change.validation_errors]
    if invalid:
        raise HTTPException(status_code=409, detail={"code": "invalid_changes", "message": f"Changes require correction: {', '.join(invalid)}"})
    try:
        checkpoint = request.app.state.checkpoint_service.apply(state["workspace_id"], selected)
    except WorkspaceError as exc:
        _raise_http(exc)
    for change in selected:
        change.status = "applied"
    proposal.status = "applied" if all(change.status == "applied" for change in proposal.changes) else "pending"
    proposal.checkpoint_id = checkpoint.checkpoint_id
    state["status"] = "applied"
    state["progress"] = [*state.get("progress", []), "Applying approved changes", "Completed"]
    return AgentTaskResponse(task_id=task_id, status="applied", progress=state["progress"], plan=state.get("plan", ""), changes=proposal)

