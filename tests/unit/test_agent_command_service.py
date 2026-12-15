import pytest
import asyncio

from backend.services.agent_command_service import AgentCommandError, AgentCommandService
from backend.services.workspace_service import WorkspaceService


def service_for(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    return workspace, workspace_id, AgentCommandService(workspace)


def test_command_policy_rejects_shell_and_unsafe_paths(tmp_path):
    _, workspace_id, service = service_for(tmp_path)
    with pytest.raises(AgentCommandError):
        service.validate(workspace_id, ["powershell", "-c", "echo unsafe"])
    with pytest.raises(AgentCommandError):
        service.validate(workspace_id, ["node", "../outside.js"])
    with pytest.raises(AgentCommandError):
        service.validate(workspace_id, ["python", ".env"])
    with pytest.raises(AgentCommandError):
        service.validate(workspace_id, ["python", "-c", "print('unsafe')"])


def test_command_policy_accepts_workspace_validation_commands(tmp_path):
    (tmp_path / "main.py").write_text("print('command-ok')\n", encoding="utf-8")
    _, workspace_id, service = service_for(tmp_path)
    command = service.validate(workspace_id, ["python", "main.py"])
    assert command.cwd == str(tmp_path.resolve())
    assert len(command.approval_key) == 64


@pytest.mark.asyncio
async def test_approved_command_runs_with_bounded_output(tmp_path):
    (tmp_path / "main.py").write_text("print('command-ok')\n", encoding="utf-8")
    _, workspace_id, service = service_for(tmp_path)
    command = service.validate(workspace_id, ["python", "main.py"])
    result = await service.run(workspace_id, command)
    assert result.exit_code == 0
    assert "command-ok" in result.stdout
    assert result.status == "success"


@pytest.mark.asyncio
async def test_approved_command_timeout_is_reported(tmp_path):
    (tmp_path / "sleep.py").write_text("import time\ntime.sleep(5)\n", encoding="utf-8")
    _, workspace_id, service = service_for(tmp_path)
    command = service.validate(workspace_id, ["python", "sleep.py"], timeout_seconds=1)
    result = await service.run(workspace_id, command)
    assert result.status == "timeout"
    assert result.error_category == "timeout"
    assert result.duration_ms >= 900


@pytest.mark.asyncio
async def test_approved_command_can_be_cancelled(tmp_path):
    (tmp_path / "sleep.py").write_text("import time\ntime.sleep(5)\n", encoding="utf-8")
    _, workspace_id, service = service_for(tmp_path)
    command = service.validate(workspace_id, ["python", "sleep.py"])
    cancelled = asyncio.Event()
    run = asyncio.create_task(service.run(workspace_id, command, is_cancelled=cancelled.is_set))
    await asyncio.sleep(0.2)
    cancelled.set()
    result = await asyncio.wait_for(run, timeout=5)
    assert result.status == "cancelled"
    assert result.error_category == "cancelled"
