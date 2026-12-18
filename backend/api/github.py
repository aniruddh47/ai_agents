"""GitHub OAuth and repository operations for the agent API."""

from __future__ import annotations

import secrets
from html import escape
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from backend.integrations.github import GitHubIntegration, GitHubIntegrationError

router = APIRouter(prefix="/api/v1/github", tags=["GitHub"])
legacy_oauth_router = APIRouter(prefix="/api/github", tags=["GitHub OAuth compatibility"])


class RepositoryRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=350)
    private: bool = True
    confirmed: bool = False


class BranchRequest(BaseModel):
    repository: str
    name: str = Field(min_length=1, max_length=250)
    confirmed: bool = False


class PullRequestRequest(BaseModel):
    repository: str
    title: str = Field(min_length=1, max_length=256)
    body: str = ""
    head: str
    base: str
    draft: bool = False
    confirmed: bool = False


class PullRequestChange(BaseModel):
    repository: str
    number: int
    state: str = "closed"
    confirmed: bool = False


class PullRequestReview(BaseModel):
    repository: str
    number: int
    event: str = "COMMENT"
    body: str = ""
    confirmed: bool = False


class PullRequestMerge(BaseModel):
    repository: str
    number: int
    method: str = "merge"
    confirmed: bool = False


class IssueChange(BaseModel):
    repository: str
    number: int
    state: str = "open"
    title: str | None = None
    body: str | None = None
    labels: list[str] | None = None
    assignees: list[str] | None = None
    confirmed: bool = False


class IssueRequest(BaseModel):
    repository: str
    title: str = Field(min_length=1, max_length=256)
    body: str = ""
    labels: list[str] = Field(default_factory=list)
    assignees: list[str] = Field(default_factory=list)
    confirmed: bool = False


class TextAction(BaseModel):
    repository: str
    number: int
    body: str = ""
    confirmed: bool = False


class WorkflowDispatch(BaseModel):
    repository: str
    workflow: str
    ref: str
    inputs: dict[str, str] = Field(default_factory=dict)
    confirmed: bool = False


class WorkflowRunAction(BaseModel):
    repository: str
    run_id: int
    action: str
    confirmed: bool = False


class ReleaseRequest(BaseModel):
    repository: str
    tag: str
    name: str
    body: str = ""
    draft: bool = False
    prerelease: bool = False
    release_id: int = 0
    confirmed: bool = False


class NotificationRead(BaseModel):
    thread_id: str


class GitHubAPIError(HTTPException):
    def __init__(self, exc: GitHubIntegrationError):
        super().__init__(status_code=409, detail=str(exc))


async def _run(operation):
    try:
        return await operation
    except GitHubIntegrationError as exc:
        raise GitHubAPIError(exc) from None


def _client(request: Request) -> GitHubIntegration:
    return request.app.state.github


def _confirmed(confirmed: bool) -> None:
    if not confirmed:
        raise HTTPException(status_code=400, detail="Confirm this GitHub operation explicitly")


def _require_access(request: Request) -> None:
    settings = request.app.state.settings
    if settings.app_env != "development":
        token = request.headers.get("x-development-token", "")
        session_token = getattr(request.app.state, "session_token", "")
        configured_token = getattr(settings, "development_api_token", "") or ""
        if not any(candidate and secrets.compare_digest(token, candidate) for candidate in (session_token, configured_token)):
            raise HTTPException(status_code=403, detail="Development access required")


@router.get("/account")
def account(request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    return _client(request).account()


@router.get("/oauth/start")
def oauth_start(request: Request, response: Response, select_account: bool = False) -> dict[str, str]:
    integration = _client(request)
    state = secrets.token_urlsafe(32)
    try:
        url = integration.authorization_url(state, select_account=select_account)
    except GitHubIntegrationError as exc:
        raise GitHubAPIError(exc) from None
    response.set_cookie("github_oauth_state", state, max_age=600, httponly=True, secure=request.url.scheme == "https", samesite="lax")
    return {"authorization_url": url}


@router.get("/oauth/authorize")
def oauth_authorize(request: Request) -> RedirectResponse:
    """Start OAuth in the system browser so its callback carries the state cookie."""
    integration = _client(request)
    state = secrets.token_urlsafe(32)
    try:
        url = integration.authorization_url(state)
    except GitHubIntegrationError as exc:
        raise GitHubAPIError(exc) from None
    response = RedirectResponse(url, status_code=302)
    response.set_cookie("github_oauth_state", state, max_age=600, httponly=True, secure=request.url.scheme == "https", samesite="lax")
    return response


@router.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback(request: Request, code: str, state: str, response: Response) -> HTMLResponse:
    if not state or not secrets.compare_digest(state, request.cookies.get("github_oauth_state", "")):
        raise HTTPException(status_code=400, detail="Invalid or expired GitHub OAuth state")
    connection = await _run(_client(request).connect(code))
    username = escape(str(connection.get("username") or "your GitHub account"))
    page = HTMLResponse(f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>GitHub connected</title><body style="font:16px system-ui;max-width:34rem;margin:15vh auto;padding:1.5rem;color:#202124"><h1>GitHub connected</h1><p>Connected as <strong>{username}</strong>. This window will close and return to the app.</p><button onclick="window.close()">Close window</button><script>setTimeout(() => window.close(), 900)</script></body></html>""")
    page.delete_cookie("github_oauth_state")
    return page


@legacy_oauth_router.get("/oauth/callback", response_class=HTMLResponse)
async def legacy_oauth_callback(request: Request, code: str, state: str, response: Response) -> HTMLResponse:
    """Accept the pre-v1 callback path used by existing local .env files."""
    return await oauth_callback(request, code, state, response)


@router.post("/disconnect")
async def disconnect(request: Request, _: None = Depends(_require_access)) -> dict[str, str]:
    await _run(_client(request).disconnect())
    return {"status": "disconnected"}


@router.get("/repositories")
async def repositories(request: Request, search: str = "", _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).repositories(search))


@router.get("/repositories/context")
async def repository_context(repository: str, request: Request, _: None = Depends(_require_access)) -> dict[str, str]:
    return {"context": await _run(_client(request).repository_context(repository))}


@router.post("/repositories")
async def create_repository(payload: RepositoryRequest, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).create_repository(payload.name, payload.description, payload.private))


@router.get("/branches")
async def branches(repository: str, request: Request, _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).branches(repository))


@router.get("/commits")
async def commits(repository: str, request: Request, branch: str = "", _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).commits(repository, branch))


@router.get("/compare")
async def compare_branches(repository: str, base: str, head: str, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    return await _run(_client(request).compare_branches(repository, base, head))


@router.get("/collaborators")
async def collaborators(repository: str, request: Request, _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).collaborators(repository))


@router.get("/insights")
async def repository_insights(repository: str, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    return await _run(_client(request).repository_insights(repository))


@router.post("/branches")
async def create_branch(payload: BranchRequest, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).create_branch(payload.repository, payload.name))


@router.get("/pulls")
async def pull_requests(repository: str, request: Request, state: str = "open", _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).pull_requests(repository, state))


@router.post("/pulls")
async def create_pull_request(payload: PullRequestRequest, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).create_pull_request(payload.repository, payload.title, payload.body, payload.head, payload.base, payload.draft))


@router.get("/issues")
async def issues(repository: str, request: Request, state: str = "open", search: str = "", _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).issues(repository, state, search))


@router.post("/issues")
async def create_issue(payload: IssueRequest, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).create_issue(payload.repository, payload.title, payload.body, payload.labels, payload.assignees))


@router.get("/pulls/{number}")
async def pull_request_details(number: int, repository: str, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    return await _run(_client(request).pull_request_details(repository, number))


@router.patch("/pulls")
async def update_pull_request(payload: PullRequestChange, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).update_pull_request(payload.repository, payload.number, payload.state))


@router.post("/pulls/reviews")
async def review_pull_request(payload: PullRequestReview, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).review_pull_request(payload.repository, payload.number, payload.event, payload.body))


@router.post("/pulls/merge")
async def merge_pull_request(payload: PullRequestMerge, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).merge_pull_request(payload.repository, payload.number, payload.method))


@router.post("/pulls/comments")
async def comment_pull_request(payload: TextAction, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).add_pull_request_comment(payload.repository, payload.number, payload.body))


@router.get("/issues/{number}/comments")
async def issue_comments(number: int, repository: str, request: Request, _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).pull_request_comments(repository, number))


@router.patch("/issues")
async def update_issue(payload: IssueChange, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).update_issue(payload.repository, payload.number, payload.state, payload.title, payload.body, payload.labels, payload.assignees))


@router.post("/issues/comments")
async def comment_issue(payload: TextAction, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).comment_issue(payload.repository, payload.number, payload.body))


@router.get("/actions")
async def actions(repository: str, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    return await _run(_client(request).workflows_and_runs(repository))


@router.get("/actions/runs/{run_id}/jobs")
async def workflow_jobs(run_id: int, repository: str, request: Request, _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).workflow_jobs(repository, run_id))


@router.get("/actions/runs/{run_id}/logs")
async def workflow_logs(run_id: int, repository: str, request: Request, _: None = Depends(_require_access)) -> dict[str, str]:
    return {"logs": await _run(_client(request).workflow_run_logs(repository, run_id))}


@router.post("/actions/dispatch")
async def dispatch_workflow(payload: WorkflowDispatch, request: Request, _: None = Depends(_require_access)) -> dict[str, str]:
    _confirmed(payload.confirmed)
    await _run(_client(request).dispatch_workflow(payload.repository, payload.workflow, payload.ref, payload.inputs))
    return {"status": "dispatched"}


@router.post("/actions/run")
async def workflow_run_action(payload: WorkflowRunAction, request: Request, _: None = Depends(_require_access)) -> dict[str, str]:
    _confirmed(payload.confirmed)
    await _run(_client(request).update_workflow_run(payload.repository, payload.run_id, payload.action))
    return {"status": "updated"}


@router.get("/releases")
async def releases(repository: str, request: Request, _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).releases(repository))


@router.post("/releases")
async def create_release(payload: ReleaseRequest, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).create_release(payload.repository, payload.tag, payload.name, payload.body, payload.draft, payload.prerelease))


@router.patch("/releases")
async def update_release(payload: ReleaseRequest, request: Request, _: None = Depends(_require_access)) -> dict[str, Any]:
    _confirmed(payload.confirmed)
    return await _run(_client(request).update_release(payload.repository, payload.release_id, payload.tag, payload.name, payload.body, payload.draft, payload.prerelease))


@router.delete("/releases")
async def delete_release(payload: ReleaseRequest, request: Request, _: None = Depends(_require_access)) -> dict[str, str]:
    _confirmed(payload.confirmed)
    await _run(_client(request).delete_release(payload.repository, payload.release_id))
    return {"status": "deleted"}


@router.get("/notifications")
async def notifications(request: Request, _: None = Depends(_require_access)) -> list[dict[str, Any]]:
    return await _run(_client(request).notifications())


@router.post("/notifications/read")
async def mark_notification_read(payload: NotificationRead, request: Request, _: None = Depends(_require_access)) -> dict[str, str]:
    await _run(_client(request).mark_notification_read(payload.thread_id))
    return {"status": "read"}
