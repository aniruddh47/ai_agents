"""Local first-party extension marketplace APIs."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from backend.services.extension_service import ExtensionError
from backend.services.workspace_service import WorkspaceError

router = APIRouter(prefix="/api/v1/extensions", tags=["Extensions"])


class ScopeRequest(BaseModel):
    scope: Literal["user", "workspace"] = "user"
    workspace_path: str | None = Field(default=None, max_length=4_000)


class EnabledRequest(ScopeRequest):
    enabled: bool


class ConfigurationRequest(ScopeRequest):
    configuration: dict[str, Any] = Field(default_factory=dict)


class ExecuteRequest(ScopeRequest):
    input: dict[str, Any] = Field(default_factory=dict)


def _extensions(request: Request):
    return request.app.state.extensions


def _call(operation):
    try:
        return operation()
    except ExtensionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("")
def list_extensions(request: Request, scope: Literal["user", "workspace"] = "user", workspace_path: str | None = None, query: str = "", category: str = "all", sort: Literal["popular", "name", "category"] = "popular", x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> list[dict[str, Any]]:
    service = _extensions(request)
    return _call(lambda: service.catalog(x_mantis_profile, scope, workspace_path, query=query, category=category, sort=sort))


@router.get("/installed")
def installed_extensions(request: Request, scope: Literal["user", "workspace"] = "user", workspace_path: str | None = None, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> list[dict[str, Any]]:
    service = _extensions(request)
    return _call(lambda: service.installed(x_mantis_profile, scope, workspace_path))


@router.get("/agent-tools")
def agent_tools(request: Request, workspace_path: str | None = None, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> list[dict[str, Any]]:
    service = _extensions(request)
    return _call(lambda: service.agent_tools(x_mantis_profile, workspace_path))


@router.get("/{extension_id}")
def extension_detail(extension_id: str, request: Request, scope: Literal["user", "workspace"] = "user", workspace_path: str | None = None, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> dict[str, Any]:
    service = _extensions(request)
    return _call(lambda: service.details(x_mantis_profile, extension_id, scope, workspace_path))


@router.post("/{extension_id}/install")
def install_extension(extension_id: str, payload: ScopeRequest, request: Request, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> dict[str, Any]:
    service = _extensions(request)
    return _call(lambda: service.install(x_mantis_profile, extension_id, payload.scope, payload.workspace_path))


@router.delete("/{extension_id}")
def uninstall_extension(extension_id: str, request: Request, scope: Literal["user", "workspace"] = "user", workspace_path: str | None = None, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> dict[str, str]:
    service = _extensions(request)
    _call(lambda: service.uninstall(x_mantis_profile, extension_id, scope, workspace_path))
    return {"status": "uninstalled", "extension_id": extension_id}


@router.patch("/{extension_id}/enabled")
def enable_extension(extension_id: str, payload: EnabledRequest, request: Request, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> dict[str, Any]:
    service = _extensions(request)
    return _call(lambda: service.set_enabled(x_mantis_profile, extension_id, payload.enabled, payload.scope, payload.workspace_path))


@router.post("/{extension_id}/update")
def update_extension(extension_id: str, payload: ScopeRequest, request: Request, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> dict[str, Any]:
    service = _extensions(request)
    return _call(lambda: service.update(x_mantis_profile, extension_id, payload.scope, payload.workspace_path))


@router.put("/{extension_id}/configuration")
def configure_extension(extension_id: str, payload: ConfigurationRequest, request: Request, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> dict[str, Any]:
    service = _extensions(request)
    return _call(lambda: service.configure(x_mantis_profile, extension_id, payload.configuration, payload.scope, payload.workspace_path))


@router.get("/{extension_id}/logs")
def extension_logs(extension_id: str, request: Request, workspace_path: str | None = None, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> list[dict[str, Any]]:
    return _call(lambda: _extensions(request).logs(x_mantis_profile, extension_id, workspace_path))


@router.post("/{extension_id}/run")
async def run_extension(extension_id: str, payload: ExecuteRequest, request: Request, x_mantis_profile: str | None = Header(default=None, alias="X-Mantis-Profile")) -> dict[str, Any]:
    workspace_path = None
    if payload.workspace_path:
        try:
            _, root = request.app.state.workspace_service.open_workspace(payload.workspace_path)
            workspace_path = str(root)
        except (WorkspaceError, OSError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    try:
        return await _extensions(request).execute(x_mantis_profile, extension_id, payload.input, gateway=request.app.state.gateway, workspace_path=workspace_path)
    except ExtensionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

