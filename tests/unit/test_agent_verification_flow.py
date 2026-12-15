from types import SimpleNamespace

import pytest

from backend.agents.development.schemas import AgentCommandResult
from backend.services.agent_service import AgentService
from backend.services.edit_service import EditService
from backend.services.workspace_service import WorkspaceService


@pytest.mark.asyncio
async def test_verification_failure_is_recorded_and_identical_failure_stops_retry(tmp_path):
    (tmp_path / "main.py").write_text("pass\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    gateway = SimpleNamespace(settings=SimpleNamespace(agent_validation_retries=3))
    service = AgentService(gateway, workspace, EditService(gateway, workspace))
    command = service.loop.command_service.validate(workspace_id, ["python", "main.py"])
    failed_result = AgentCommandResult(
        command=command.command, exit_code=1, stdout="", stderr="AssertionError: expected 2",
        duration_ms=12, status="failed", error_category="code",
    )

    async def run(*_args, **_kwargs):
        return failed_result

    service.loop.command_service.run = run
    repair_calls = 0

    async def stage_repair(task_id, _check_name, _failure):
        nonlocal repair_calls
        repair_calls += 1
        state = service.tasks[task_id]
        state["repair_attempts"] += 1
        state["status"] = "pending_approval"

    service._repair_from_verification = stage_repair
    service.tasks["task"] = {
        "task_id": "task", "workspace_id": workspace_id, "task": "Fix the test",
        "progress": [], "status": "pending_command", "pending_command": command,
        "pending_command_purpose": "verification", "verification_plan": [{"name": "Python tests", "command": command}],
        "verification_index": 0, "verification_status": "awaiting_approval", "verification_attempts": [],
        "verification_failures_seen": set(), "repair_attempts": 0,
    }

    first = await service.approve_command("task")
    assert first.verification_attempts[0].status == "failed"
    assert first.repair_attempts == 1
    assert first.status == "pending_approval"

    state = service.tasks["task"]
    state.update(status="pending_command", pending_command=command, pending_command_purpose="verification")
    second = await service.approve_command("task")
    assert second.status == "failed"
    assert second.verification_status == "failed"
    assert "repeated the same failure" in second.error
    assert repair_calls == 1
