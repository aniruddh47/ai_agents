"""Offline fault-injection coverage for the AgentLoop execution boundary."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone

import pytest

from backend.agents.development.schemas import AgentPlan, CommandApprovalRequest, PlanningStep
from backend.core.config import Settings, get_model_catalog
from backend.core.exceptions import ProviderError
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_execution_service import AgentExecutionService, AgentExecutionStore
from backend.services.agent_result_handler import AgentResultHandler, UnknownAgentOutcomeError
from backend.services.agent_loop import AgentLoop
from backend.services.checkpoint_service import CheckpointService
from backend.services.edit_service import EditService
from backend.services.run_store import RunStore
from backend.services.workspace_service import WorkspaceService


def tool_call(call_id: str, name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class PlanningFixture:
    def __init__(self, plan: AgentPlan):
        self.plan = plan

    def get(self, plan_id: str) -> AgentPlan:
        assert plan_id == self.plan.plan_id
        return self.plan


class ContextFixture:
    def build_context(self, workspace_id: str, **_: object) -> tuple[str, list[str]]:
        return "AUTHORIZED CONTEXT", []


def make_plan(workspace_id: str, conversation_id: str = "fault-conversation") -> AgentPlan:
    now = datetime.now(timezone.utc)
    return AgentPlan(
        plan_id="fault-plan",
        task_id="fault-task",
        workspace_id=workspace_id,
        workspace_path="fixture",
        conversation_id=conversation_id,
        original_request="Execute the fault-injection fixture.",
        objective="Execute the fault-injection fixture.",
        status="APPROVED_PENDING_EXECUTION",
        created_at=now,
        updated_at=now,
        content_hash="f" * 64,
        steps=[PlanningStep(step_id="work", order=1, title="Work", description="Perform the scripted work", proposed_operation="create")],
    )


def gateway_for(scripted: list[dict[str, object] | Exception]) -> tuple[ModelGateway, MockProvider]:
    provider = MockProvider(scripted_responses=scripted)
    gateway = ModelGateway(
        provider,
        settings=Settings(model_provider="mock", model_max_retries=0),
        catalog=get_model_catalog(),
    )
    return gateway, provider


async def wait_for(service: AgentExecutionService, execution_id: str, status: str, attempts: int = 300):
    for _ in range(attempts):
        record = service.store.get(execution_id)
        if record and record.status == status:
            return record
        await asyncio.sleep(0.01)
    raise AssertionError(f"execution did not reach {status}: {service.store.get(execution_id)}")


def plan_service(tmp_path, scripted: list[dict[str, object] | Exception]):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    plan = make_plan(workspace_id)
    gateway, provider = gateway_for(scripted)
    run_store = RunStore(tmp_path / "runs.sqlite3")
    edit = EditService(gateway, workspace)
    loop = AgentLoop(gateway, workspace, edit, run_store=run_store)
    store = AgentExecutionStore(tmp_path / "executions.sqlite3")
    service = AgentExecutionService(
        workspace,
        ContextFixture(),
        PlanningFixture(plan),
        loop,
        edit,
        store,
        checkpoint_service=CheckpointService(workspace, tmp_path / "checkpoints.json"),
        execution_engine="agent_loop",
    )
    return service, plan, workspace_id, provider, loop, run_store


@pytest.mark.asyncio
async def test_plan_only_answer_has_one_terminal_state(tmp_path):
    service, plan, workspace_id, _, _, _ = plan_service(tmp_path, [{"content": "Plan-only answer with evidence."}])
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    completed = await wait_for(service, record.execution_id, "COMPLETED")
    assert completed.steps[0].status == "COMPLETED"
    assert completed.steps[0].output_summary.startswith("No files changed.")
    service.close()


@pytest.mark.asyncio
async def test_empty_response_is_a_clear_failed_state(tmp_path):
    service, plan, workspace_id, _, _, _ = plan_service(tmp_path, [{"content": ""}])
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    failed = await wait_for(service, record.execution_id, "FAILED")
    assert "empty_response" in (failed.error or "")
    service.close()


@pytest.mark.asyncio
async def test_max_tokens_cutoff_persists_a_tool_result(tmp_path):
    (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    gateway, _ = gateway_for([{"tool_calls": [tool_call("cutoff", "read_file", {"path": "main.py"})]}])
    run_store = RunStore(tmp_path / "runs.sqlite3")
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace), run_store=run_store)
    result = await loop.run(
        task_id="max-token-cutoff",
        workspace_id=workspace_id,
        task="Read the file",
        context="",
        progress=[],
        is_cancelled=lambda: False,
        budgets={"max_steps": 2, "max_tokens": 1},
        allow_fallback=False,
    )
    assert result.budget_reason and "token" in result.budget_reason.lower()
    history = [item["message"] for item in run_store.messages("max-token-cutoff")]
    assert any(item.get("role") == "tool" and item.get("tool_call_id") == "cutoff" for item in history)


@pytest.mark.asyncio
async def test_plan_ask_user_waits_for_answer(tmp_path):
    service, plan, workspace_id, _, _, _ = plan_service(tmp_path, [{"tool_calls": [tool_call("ask", "ask_user", {"question": "Which file?", "options": ["main.py"]})]}])
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_USER")
    assert "Which file?" in (waiting.error or "") or any("Which file?" in item for item in waiting.logs)
    assert waiting.question == "Which file?"
    service.close()


@pytest.mark.asyncio
async def test_plan_run_command_is_approval_gated_and_resumes(tmp_path):
    (tmp_path / "main.py").write_text("print('fault output')\n", encoding="utf-8")
    service, plan, workspace_id, provider, _, run_store = plan_service(
        tmp_path,
        [
            {"tool_calls": [tool_call("run", "run_command", {"command": [sys.executable, "main.py"]})]},
            {"tool_calls": [tool_call("edit", "edit_file", {"path": "main.py", "old_str": "fault output", "new_str": "resumed"})]},
            {"tool_calls": [tool_call("finish", "finish", {"summary": "Resumed."})]},
        ],
    )
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    command = waiting.commands[0]
    await service.approve_command(command.command_id, CommandApprovalRequest(workspace_id=workspace_id, conversation_id=plan.conversation_id, payload_hash=command.payload_hash))
    resumed = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    assert resumed.commands[0].execution_state == "COMPLETED"
    assert "fault output" in resumed.commands[0].stdout
    assert any("Approved AgentLoop command result" in str(item.get("content", "")) for item in provider.calls[1].messages)
    assert any("Approved AgentLoop command result" in str(item["message"].get("content", "")) for item in run_store.messages(record.execution_id))
    service.close()


@pytest.mark.asyncio
async def test_rejected_command_is_blocked(tmp_path):
    service, plan, workspace_id, _, _, _ = plan_service(tmp_path, [{"tool_calls": [tool_call("run", "run_command", {"command": [sys.executable, "main.py"]})]}])
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    command = waiting.commands[0]
    await service.reject_command(command.command_id, CommandApprovalRequest(workspace_id=workspace_id, conversation_id=plan.conversation_id, payload_hash=command.payload_hash))
    blocked = await wait_for(service, record.execution_id, "BLOCKED")
    assert blocked.commands[0].approval_state == "REJECTED"
    service.close()


@pytest.mark.asyncio
async def test_tool_error_is_recorded_without_silent_success(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    gateway, _ = gateway_for([{"tool_calls": [tool_call("missing", "read_file", {"path": "missing.py"})]}])
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    result = await loop.run(task_id="tool-error", workspace_id=workspace_id, task="Read missing", context="", progress=[], is_cancelled=lambda: False, budgets={"max_steps": 1}, allow_fallback=False)
    assert result.budget_reason is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["rate_limited", "usage_limit"])
async def test_provider_stops_wait_instead_of_failing(category, tmp_path):
    error = ProviderError(category, code=category, category=category, retry_after_seconds=120 if category == "rate_limited" else None, next_retry_at=123.0)
    service, plan, workspace_id, _, _, _ = plan_service(tmp_path, [error])
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_PROVIDER")
    assert waiting.error and category in waiting.error
    service.close()


@pytest.mark.asyncio
async def test_waiting_for_provider_resume_restarts_agent_loop(tmp_path):
    error = ProviderError("rate limited", code="rate_limited", category="rate_limited", retry_after_seconds=120, next_retry_at=123.0)
    service, plan, workspace_id, _, _, _ = plan_service(
        tmp_path,
        [error, {"tool_calls": [tool_call("finish-after-provider", "finish", {"summary": "Provider recovered."})]}],
    )
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_PROVIDER")
    assert waiting.error and "rate_limited" in waiting.error
    await service.resume(record.execution_id, workspace_id, plan.conversation_id)
    completed = await wait_for(service, record.execution_id, "COMPLETED")
    assert completed.steps[0].output_summary.startswith("No files changed.")
    service.close()


@pytest.mark.asyncio
async def test_restart_during_approval_preserves_the_card(tmp_path):
    service, plan, workspace_id, _, _, _ = plan_service(tmp_path, [{"tool_calls": [tool_call("run", "run_command", {"command": [sys.executable, "main.py"]})]}])
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    service.close()
    replacement = AgentExecutionService(
        service.workspace_service,
        ContextFixture(),
        PlanningFixture(plan),
        service.agent_loop,
        service.edit_service,
        service.store,
        checkpoint_service=service.checkpoint_service,
        execution_engine="agent_loop",
    )
    restored = await replacement.get(record.execution_id, workspace_id, plan.conversation_id)
    assert restored.status == "WAITING_FOR_APPROVAL"
    assert restored.commands[0].command_id == waiting.commands[0].command_id
    replacement.close()


@pytest.mark.asyncio
async def test_double_start_returns_one_execution(tmp_path):
    service, plan, workspace_id, _, _, _ = plan_service(tmp_path, [{"content": "done"}])
    first = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    second = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    assert second.execution_id == first.execution_id
    service.close()


@pytest.mark.asyncio
async def test_step_limit_has_one_budget_state(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    gateway, _ = gateway_for([{"tool_calls": [tool_call("list", "list_files", {})]}])
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    result = await loop.run(task_id="step-limit", workspace_id=workspace_id, task="Explore", context="", progress=[], is_cancelled=lambda: False, budgets={"max_steps": 1}, allow_fallback=False)
    assert result.budget_reason == "Maximum step budget reached (1)."


@pytest.mark.asyncio
async def test_cost_limit_is_enforced(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    gateway, _ = gateway_for([{"content": "should be blocked by cost"}])
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    result = await loop.run(task_id="cost-limit", workspace_id=workspace_id, task="Cost", context="", progress=[], is_cancelled=lambda: False, budgets={"max_cost_usd": 0.0}, allow_fallback=False)
    assert result.budget_reason and "cost" in result.budget_reason.lower()


@pytest.mark.asyncio
async def test_agent_loop_execution_never_enters_legacy_step_runner(tmp_path):
    service, plan, workspace_id, _, _, _ = plan_service(tmp_path, [{"content": "done"}])
    legacy_calls: list[str] = []

    async def legacy_step(*_: object, **__: object) -> None:
        legacy_calls.append("legacy")
        raise AssertionError("agent_loop execution entered legacy _run_step")

    service._run_step = legacy_step  # type: ignore[method-assign]
    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    await wait_for(service, record.execution_id, "COMPLETED")
    assert legacy_calls == []
    service.close()


def test_unknown_provider_stop_reason_raises_a_clear_error():
    with pytest.raises(UnknownAgentOutcomeError, match="Unknown provider stop_reason"):
        AgentResultHandler.handle(
            type("Result", (), {"summary": "done", "provider_metadata": {"stop_reason": "future_reason"}})()
        )
