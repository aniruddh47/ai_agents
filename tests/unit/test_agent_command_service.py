import pytest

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


def test_command_policy_accepts_approved_unittest_discovery(tmp_path):
    _, workspace_id, service = service_for(tmp_path)
    command = service.validate(workspace_id, ["python", "-m", "unittest", "discover"])
    assert command.command == ["python", "-m", "unittest", "discover"]

    with pytest.raises(AgentCommandError, match="unittest discover"):
        service.validate(workspace_id, ["python", "-m", "unittest", "-c", "unsafe"])


@pytest.mark.asyncio
async def test_approved_command_runs_with_bounded_output(tmp_path):
    (tmp_path / "main.py").write_text("print('command-ok')\n", encoding="utf-8")
    _, workspace_id, service = service_for(tmp_path)
    command = service.validate(workspace_id, ["python", "main.py"])
    result = await service.run(workspace_id, command)
    assert result.exit_code == 0
    assert "command-ok" in result.stdout
