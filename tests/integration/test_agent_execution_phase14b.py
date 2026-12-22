"""Offline Phase 1.4B execution state and approval-boundary tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.agents.development.schemas import AgentPlan, ChangeSet, ExecutionRecord, ExecutionStep, PlanningStep, ProposedChange
from backend.core.config import Settings
from backend.main import create_app
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_execution_service import AgentExecutionError, AgentExecutionService, AgentExecutionStore
from backend.services.workspace_service import WorkspaceService


class FakePlanning:
    def __init__(self, plan: AgentPlan):
        self.plan = plan

    def get(self, plan_id: str) -> AgentPlan:
        if plan_id != self.plan.plan_id:
            raise AgentExecutionError("missing", code="unknown_plan")
        return self.plan


class FakeContext:
    def build_context(self, workspace_id: str, **_: object) -> tuple[str, list[str]]:
        return "AUTHORIZED CONTEXT", []


class FakeLoop:
    async def run(self, **_: object) -> SimpleNamespace:
        return SimpleNamespace(summary="Offline verification completed.", cancelled=False, provider_error=None, pending_question=None, budget_reason=None)


class FakeEdit:
    def __init__(self):
        self.proposals: dict[str, ChangeSet] = {}

    async def propose(self, task_id: str, workspace_id: str, task: str, context: str) -> ChangeSet:
        proposal = ChangeSet(
            task_id=task_id,
            workspace_id=workspace_id,
            instruction=task,
            summary="Offline edit proposal",
            changes=[ProposedChange(path="src/app.py", change_type="create", proposed_content="print('ok')\n")],
            model_used="mock",
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            latency_ms=1,
        )
        self.proposals[task_id] = proposal
        return proposal

    def register(self, proposal: ChangeSet) -> None:
        self.proposals[proposal.task_id] = proposal


def make_plan(workspace_id: str, *, status: str = "APPROVED_PENDING_EXECUTION", steps: list[PlanningStep] | None = None) -> AgentPlan:
    now = datetime.now(timezone.utc)
    return AgentPlan(
        plan_id="plan-1", task_id="task-1", workspace_id=workspace_id, workspace_path="fixture",
        original_request="Build the fixture", objective="Build the fixture", status=status,
        created_at=now, updated_at=now, content_hash="a" * 64,
        steps=steps or [
            PlanningStep(step_id="review", order=1, title="Review scope", description="Review the authorized context", proposed_operation="review"),
            PlanningStep(step_id="edit", order=2, title="Prepare code", description="Create the requested code", proposed_operation="create", dependencies=["review"]),
        ],
    )


def service_for(tmp_path, plan: AgentPlan) -> tuple[AgentExecutionService, AgentExecutionStore, WorkspaceService]:
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    plan.workspace_id = workspace_id
    planning = FakePlanning(plan)
    store = AgentExecutionStore(tmp_path / "executions.sqlite3")
    edit = FakeEdit()
    service = AgentExecutionService(workspace, FakeContext(), planning, FakeLoop(), edit, store)
    return service, store, workspace


async def wait_for(service: AgentExecutionService, execution_id: str, status: str) -> ExecutionRecord:
    for _ in range(100):
        record = service.store.get(execution_id)
        if record and record.status == status:
            return record
        await asyncio.sleep(0.01)
    raise AssertionError(f"execution did not reach {status}: {service.store.get(execution_id)}")


@pytest.mark.asyncio
async def test_only_approved_plans_can_start(tmp_path):
    service, store, workspace = service_for(tmp_path, make_plan("placeholder", status="AWAITING_APPROVAL"))
    with pytest.raises(AgentExecutionError, match="approved"):
        await service.start("plan-1", next(iter(workspace._workspaces)), None)
    service.close(); store.close()


@pytest.mark.asyncio
async def test_sequential_steps_and_dependencies_are_persisted(tmp_path):
    service, store, workspace = service_for(tmp_path, make_plan("placeholder"))
    workspace_id = next(iter(workspace._workspaces))
    record = await service.start("plan-1", workspace_id, None)
    completed = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    assert [item.status for item in completed.steps] == ["COMPLETED", "WAITING_FOR_APPROVAL"]
    assert completed.current_step_id == "edit"
    assert store.get(record.execution_id).steps[0].output_summary
    service.close()


@pytest.mark.asyncio
async def test_duplicate_start_returns_same_execution(tmp_path):
    service, _, workspace = service_for(tmp_path, make_plan("placeholder"))
    workspace_id = next(iter(workspace._workspaces))
    first = await service.start("plan-1", workspace_id, None)
    second = await service.start("plan-1", workspace_id, None)
    assert first.execution_id == second.execution_id
    service.close()


@pytest.mark.asyncio
async def test_edit_step_waits_for_explicit_proposal_decision(tmp_path):
    service, _, workspace = service_for(tmp_path, make_plan("placeholder"))
    workspace_id = next(iter(workspace._workspaces))
    record = await service.start("plan-1", workspace_id, None)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    assert waiting.steps[1].proposal_id
    proposal = service.edit_service.proposals[f"{record.execution_id}:edit"]
    proposal.status = "applied"
    proposal.changes[0].status = "applied"
    await service.on_edit_decision(proposal, True)
    assert (await wait_for(service, record.execution_id, "COMPLETED")).steps[1].status == "COMPLETED"
    service.close()


@pytest.mark.asyncio
async def test_rejected_proposal_blocks_execution(tmp_path):
    service, _, workspace = service_for(tmp_path, make_plan("placeholder"))
    workspace_id = next(iter(workspace._workspaces))
    record = await service.start("plan-1", workspace_id, None)
    await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    proposal = service.edit_service.proposals[f"{record.execution_id}:edit"]
    await service.on_edit_decision(proposal, False)
    assert service.store.get(record.execution_id).status == "BLOCKED"
    service.close()


@pytest.mark.asyncio
async def test_pause_resume_and_cancel_are_persisted(tmp_path):
    service, _, workspace = service_for(tmp_path, make_plan("placeholder"))
    workspace_id = next(iter(workspace._workspaces))
    record = await service.start("plan-1", workspace_id, None)
    paused = await service.pause(record.execution_id, workspace_id, None)
    assert paused.status == "PAUSED"
    resumed = await service.resume(record.execution_id, workspace_id, None)
    assert resumed.status in {"READY", "RUNNING"}
    cancelled = await service.cancel(record.execution_id, workspace_id, None)
    assert cancelled.status == "CANCELLED"
    service.close()


@pytest.mark.asyncio
async def test_invalid_dependency_is_rejected_before_execution(tmp_path):
    steps = [PlanningStep(step_id="one", order=1, title="one", description="one", proposed_operation="review", dependencies=["missing"])]
    service, _, workspace = service_for(tmp_path, make_plan("placeholder", steps=steps))
    with pytest.raises(AgentExecutionError, match="dependency"):
        await service.start("plan-1", next(iter(workspace._workspaces)), None)
    service.close()


@pytest.mark.asyncio
async def test_workspace_and_conversation_scope_is_enforced(tmp_path):
    service, _, workspace = service_for(tmp_path, make_plan("placeholder"))
    workspace_id = next(iter(workspace._workspaces))
    record = await service.start("plan-1", workspace_id, None)
    with pytest.raises(AgentExecutionError, match="workspace and conversation"):
        await service.get(record.execution_id, "other-workspace", None)
    service.close()


def test_restart_recovers_running_execution_to_paused(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    plan = make_plan(workspace_id)
    store = AgentExecutionStore(tmp_path / "executions.sqlite3")
    record = ExecutionRecord(plan_id=plan.plan_id, task_id=plan.task_id, workspace_id=workspace_id, plan_revision=1, plan_content_hash="a" * 64, original_request="x", status="RUNNING", steps=[])
    store.save(record)
    service = AgentExecutionService(workspace, FakeContext(), FakePlanning(plan), FakeLoop(), FakeEdit(), store)
    assert store.get(record.execution_id).status == "PAUSED"
    assert "restarted" in (store.get(record.execution_id).error or "")
    service.close()


@pytest.mark.asyncio
async def test_execution_has_no_terminal_execution_path(tmp_path):
    service, _, _ = service_for(tmp_path, make_plan("placeholder"))
    assert not hasattr(service, "start_command")
    assert not hasattr(service, "stream")
    service.close()


def test_execution_api_returns_persisted_status(tmp_path):
    settings = Settings(model_max_retries=0)
    app = create_app(settings=settings, gateway=ModelGateway(MockProvider(), settings=settings), agent_execution_db_path=tmp_path / "api-executions.sqlite3", planning_db_path=tmp_path / "api-plans.sqlite3")
    with TestClient(app, headers={"Origin": "http://127.0.0.1:5173", "X-Development-Token": app.state.session_token}) as client:
        opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path), "trusted": True})
        workspace_id = opened.json()["workspace_id"]
        plan = make_plan(workspace_id, steps=[PlanningStep(step_id="review", order=1, title="Review", description="Review context", proposed_operation="review")])
        app.state.planning_service.store.save(plan)
        started = client.post(f"/api/v1/development/planning/{plan.plan_id}/execute", json={"workspace_id": workspace_id, "revision": 1, "content_hash": plan.content_hash})
        assert started.status_code == 200, started.text
        execution_id = started.json()["execution_id"]
        import time
        result = started
        for _ in range(50):
            result = client.get(f"/api/v1/development/executions/{execution_id}", params={"workspace_id": workspace_id})
            if result.json()["status"] == "COMPLETED":
                break
            time.sleep(0.01)
        assert result.json()["status"] == "COMPLETED"
