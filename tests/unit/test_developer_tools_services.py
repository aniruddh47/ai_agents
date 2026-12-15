import pytest

from backend.services.developer_tools_service import ApiPlaygroundService, DatabaseConsoleService, DeveloperToolsError
from backend.services.live_preview_service import LivePreviewService
from backend.services.debugger_service import DebuggerService
from backend.services.process_environment import sanitized_process_environment
from backend.services.workspace_service import WorkspaceService


@pytest.mark.asyncio
async def test_api_playground_blocks_private_destinations(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = ApiPlaygroundService(workspace)

    with pytest.raises(DeveloperToolsError, match="local or private"):
        await service.send(workspace_id, {"method": "GET", "url": "http://127.0.0.1:8000/health"})


@pytest.mark.asyncio
async def test_api_playground_requires_confirmation_for_mutations(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = ApiPlaygroundService(workspace)

    with pytest.raises(DeveloperToolsError, match="Confirm"):
        await service.send(workspace_id, {"method": "DELETE", "url": "https://example.com/resource"})


def test_live_preview_detects_vite_script_without_starting_a_process(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts":{"dev":"vite"},"devDependencies":{"vite":"6"}}', encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    result = LivePreviewService(workspace).detect(workspace_id)

    assert result["framework"] == "Vite"
    assert result["script"] == "dev"


def test_project_process_environment_does_not_inherit_backend_api_secrets(monkeypatch):
    monkeypatch.setenv("PATH", "safe-runtime-path")
    monkeypatch.setenv("GROQ_API_KEY", "must-not-be-inherited")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-be-inherited")

    environment = sanitized_process_environment()

    assert environment["PATH"] == "safe-runtime-path"
    assert "GROQ_API_KEY" not in environment
    assert "AWS_SECRET_ACCESS_KEY" not in environment


def test_debugger_rejects_a_launch_target_outside_the_workspace(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    target = tmp_path.parent / "outside.py"
    target.write_text("print('no')", encoding="utf-8")
    service = DebuggerService(workspace)

    with pytest.raises(ValueError, match="outside this workspace"):
        service._validate_request(tmp_path, workspace_id, {
            "type": "request", "command": "launch", "arguments": {"program": str(target)}
        })


@pytest.mark.asyncio
async def test_database_query_enforces_read_only_and_explicit_write_confirmation(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = DatabaseConsoleService(workspace)
    service._connections[(workspace_id, "read-only")] = {"read_only": True}
    service._connections[(workspace_id, "read-write")] = {"read_only": False}
    service._execute = lambda record, query, readonly: {"query": query, "readonly": readonly}

    with pytest.raises(DeveloperToolsError, match="read-only"):
        await service.query(workspace_id, "read-only", "DELETE FROM users", confirmed=True)
    with pytest.raises(DeveloperToolsError, match="Confirm"):
        await service.query(workspace_id, "read-write", "DELETE FROM users")
    result = await service.query(workspace_id, "read-write", "DELETE FROM users", confirmed=True)
    assert result["readonly"] is False
