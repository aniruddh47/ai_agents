"""Offline Phase 1.4C approval, policy and persistence tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.agents.development.schemas import AgentPlan, PlanningStep
from backend.services.agent_command_service import AgentCommandError, AgentCommandService
from backend.services.agent_execution_service import AgentExecutionError, AgentExecutionService, AgentExecutionStore
from backend.services.controlled_tool_service import ControlledToolService
from backend.services.workspace_service import WorkspaceService
from backend.core.config import Settings
from backend.main import create_app
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway


class Planning:
    def __init__(self, plan: AgentPlan): self.plan = plan
    def get(self, plan_id: str) -> AgentPlan: return self.plan


class Context:
    def build_context(self, workspace_id: str, **_: object) -> tuple[str, list[str]]: return "", []


class Loop:
    async def run(self, **_: object) -> SimpleNamespace: return SimpleNamespace(summary="unused", cancelled=False, provider_error=None, pending_question=None, budget_reason=None)


class Edit:
    async def propose(self, *_: object) -> None: raise AssertionError("tool test must not enter EditService")
    def register(self, _: object) -> None: pass


def tool_service(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    return workspace, workspace_id, ControlledToolService(workspace)


def plan_for(workspace_id: str) -> AgentPlan:
    now = datetime.now(timezone.utc)
    return AgentPlan(
        plan_id="plan-command", task_id="task-command", workspace_id=workspace_id,
        workspace_path="fixture", conversation_id="conversation-1", original_request="Inspect project files",
        objective="Inspect project files", status="APPROVED_PENDING_EXECUTION", created_at=now, updated_at=now,
        content_hash="a" * 64, steps=[PlanningStep(step_id="command-step", order=1, title="List files", description="List authorized files", proposed_operation="command", tool_id="project_file_list")],
    )


async def wait_until(service: AgentExecutionService, execution_id: str, predicate, attempts: int = 100):
    for _ in range(attempts):
        record = service.store.get(execution_id)
        if record and predicate(record): return record
        await asyncio.sleep(0.01)
    raise AssertionError(service.store.get(execution_id))


def test_registry_has_only_controlled_tools(tmp_path):
    _, _, service = tool_service(tmp_path)
    assert {item.tool_id for item in service.list_tools()} >= {"git_status", "git_diff", "project_file_list", "project_tests", "typescript_typecheck", "production_build", "python_compile", "dependency_check"}


def test_policy_blocks_shell_install_and_secret_access(tmp_path):
    workspace, workspace_id, _ = tool_service(tmp_path)
    commands = AgentCommandService(workspace)
    for command in (["powershell", "-c", "whoami"], ["pip", "install", "requests"], ["python", ".env"], ["git", "-C", "..", "status"]):
        with pytest.raises(AgentCommandError): commands.validate(workspace_id, list(command))


@pytest.mark.asyncio
async def test_execution_waits_for_exact_command_approval_then_completes(tmp_path):
    (tmp_path / "agent-output-marker.txt").write_text("listed by Mantis", encoding="utf-8")
    workspace, workspace_id, tools = tool_service(tmp_path)
    plan = plan_for(workspace_id)
    store = AgentExecutionStore(tmp_path / "executions.sqlite3")
    service = AgentExecutionService(workspace, Context(), Planning(plan), Loop(), Edit(), store, tools)
    record = await service.start(plan.plan_id, workspace_id, "conversation-1")
    waiting = await wait_until(service, record.execution_id, lambda item: item.status == "WAITING_FOR_APPROVAL")
    command = waiting.commands[0]
    assert command.approval_state == "PENDING"
    with pytest.raises(AgentCommandError, match="exact"):
        await service.approve_command(command.command_id, __import__("backend.agents.development.schemas", fromlist=["CommandApprovalRequest"]).CommandApprovalRequest(workspace_id=workspace_id, conversation_id="conversation-1", payload_hash="b" * 64))
    from backend.agents.development.schemas import CommandApprovalRequest
    approved = await service.approve_command(command.command_id, CommandApprovalRequest(workspace_id=workspace_id, conversation_id="conversation-1", payload_hash=command.payload_hash))
    assert approved.approval_state == "APPROVED"
    completed = await wait_until(service, record.execution_id, lambda item: item.status == "COMPLETED")
    assert completed.commands[0].execution_state == "COMPLETED"
    assert "workspace-file-list" in completed.commands[0].command
    assert "agent-output-marker.txt" in completed.commands[0].stdout
    assert "agent-output-marker.txt" in completed.steps[0].output_summary
    with pytest.raises(AgentExecutionError, match="already been decided"):
        await service.approve_command(command.command_id, CommandApprovalRequest(workspace_id=workspace_id, conversation_id="conversation-1", payload_hash=command.payload_hash))
    service.close()


@pytest.mark.asyncio
async def test_rejected_command_never_runs(tmp_path):
    workspace, workspace_id, tools = tool_service(tmp_path)
    plan = plan_for(workspace_id)
    store = AgentExecutionStore(tmp_path / "executions.sqlite3")
    service = AgentExecutionService(workspace, Context(), Planning(plan), Loop(), Edit(), store, tools)
    record = await service.start(plan.plan_id, workspace_id, "conversation-1")
    waiting = await wait_until(service, record.execution_id, lambda item: item.status == "WAITING_FOR_APPROVAL")
    from backend.agents.development.schemas import CommandApprovalRequest
    command = waiting.commands[0]
    rejected = await service.reject_command(command.command_id, CommandApprovalRequest(workspace_id=workspace_id, conversation_id="conversation-1", payload_hash=command.payload_hash))
    assert rejected.approval_state == "REJECTED"
    assert service.store.get(record.execution_id).status == "BLOCKED"
    service.close()


def test_tool_payload_hash_binds_context(tmp_path):
    _, workspace_id, service = tool_service(tmp_path)
    record = service.create_record(execution_id="e", step_id="s", workspace_id=workspace_id, conversation_id="c", tool_id="git_status")
    with pytest.raises(AgentCommandError, match="exact"):
        service.verify_record(record, payload_hash="0" * 64, workspace_id=workspace_id, conversation_id="c")


@pytest.mark.asyncio
async def test_timeout_and_cancellation_cleanup_test_owned_process(tmp_path):
    script = tmp_path / "sleep.py"
    script.write_text("import time\nprint('output-before-stop', flush=True)\ntime.sleep(30)\n", encoding="utf-8")
    workspace, workspace_id, _ = tool_service(tmp_path)
    commands = AgentCommandService(workspace)
    approved = commands.validate(workspace_id, ["python", "sleep.py"], timeout_seconds=1)
    timed_out = await commands.run(workspace_id, approved, request_id="timeout-test")
    assert timed_out.timed_out is True
    assert "output-before-stop" in timed_out.stdout
    cancel_event = asyncio.Event()
    approved = commands.validate(workspace_id, ["python", "sleep.py"], timeout_seconds=30)
    task = asyncio.create_task(commands.run(workspace_id, approved, request_id="cancel-test", cancel_event=cancel_event))
    await asyncio.sleep(0.1)
    cancel_event.set()
    cancelled = await task
    assert cancelled.cancelled is True
    assert "output-before-stop" in cancelled.stdout
    assert "cancel-test" not in commands._running


@pytest.mark.asyncio
async def test_command_output_is_bounded(tmp_path):
    script = tmp_path / "output.py"
    script.write_text("print('x' * 50000)\n", encoding="utf-8")
    workspace, workspace_id, _ = tool_service(tmp_path)
    commands = AgentCommandService(workspace)
    approved = commands.validate(workspace_id, ["python", "output.py"])
    result = await commands.run(workspace_id, approved, request_id="output-test")
    assert result.exit_code == 0
    assert result.truncated is True
    assert len(result.stdout) <= commands.max_output_chars


def test_restart_marks_running_command_interrupted(tmp_path):
    workspace, workspace_id, tools = tool_service(tmp_path)
    plan = plan_for(workspace_id)
    store = AgentExecutionStore(tmp_path / "executions.sqlite3")
    from backend.agents.development.schemas import CommandRecord, ExecutionRecord, ExecutionStep
    record = ExecutionRecord(plan_id=plan.plan_id, task_id=plan.task_id, workspace_id=workspace_id, conversation_id="conversation-1", plan_revision=1, plan_content_hash=plan.content_hash, original_request="x", status="RUNNING", steps=[ExecutionStep(step_id="command-step", plan_id=plan.plan_id, title="x", description="x", status="RUNNING")], commands=[CommandRecord(execution_id="e", step_id="command-step", workspace_id=workspace_id, conversation_id="conversation-1", tool_id="git_status", command=["git", "status"], cwd=str(tmp_path.resolve()), payload_hash="a" * 64, execution_state="RUNNING", approval_state="APPROVED")])
    store.save(record)
    service = AgentExecutionService(workspace, Context(), Planning(plan), Loop(), Edit(), store, tools)
    recovered = store.get(record.execution_id)
    assert recovered.commands[0].execution_state == "INTERRUPTED"
    assert "review" in (recovered.commands[0].error or "")
    service.close()


def test_controlled_command_api_requires_approval_and_returns_result(tmp_path):
    settings = Settings(model_max_retries=0)
    app = create_app(settings=settings, gateway=ModelGateway(MockProvider(), settings=settings), agent_execution_db_path=tmp_path / "api-executions.sqlite3", planning_db_path=tmp_path / "api-plans.sqlite3")
    with TestClient(app, headers={"Origin": "http://127.0.0.1:5173", "X-Development-Token": app.state.session_token}) as client:
        opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path), "trusted": True})
        assert opened.status_code == 200, opened.text
        workspace_id = opened.json()["workspace_id"]
        plan = plan_for(workspace_id)
        app.state.planning_service.store.save(plan)
        started = client.post(f"/api/v1/development/planning/{plan.plan_id}/execute", json={"workspace_id": workspace_id, "conversation_id": "conversation-1", "revision": 1, "content_hash": plan.content_hash})
        assert started.status_code == 200, started.text
        execution_id = started.json()["execution_id"]
        command = None
        for _ in range(50):
            current = client.get(f"/api/v1/development/executions/{execution_id}", params={"workspace_id": workspace_id, "conversation_id": "conversation-1"})
            commands = current.json().get("commands", [])
            if commands:
                command = commands[0]
                break
            import time
            time.sleep(0.01)
        assert command is not None
        approved = client.post(f"/api/v1/development/commands/{command['command_id']}/approve", json={"workspace_id": workspace_id, "conversation_id": "conversation-1", "payload_hash": command["payload_hash"]})
        assert approved.status_code == 200, approved.text
        assert approved.json()["approval_state"] == "APPROVED"

