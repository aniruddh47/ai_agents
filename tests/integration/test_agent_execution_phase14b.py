"""Offline Phase 1.4B execution state and approval-boundary tests."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.agents.development.router import IntentDecision
from backend.agents.development.schemas import AgentPlan, ChangeSet, CommandApprovalRequest, ExecutionRecord, ExecutionStep, PlanningStep, ProposedChange
from backend.core.config import Settings
from backend.main import create_app
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_execution_service import AgentExecutionError, AgentExecutionService, AgentExecutionStore
from backend.services.checkpoint_service import CheckpointService, content_hash
from backend.services.agent_loop import AgentLoop
from backend.services.edit_service import EditService
from backend.services.planning_service import PlanningService
from backend.services.run_store import RunStore
from backend.services.workspace_service import WorkspaceError, WorkspaceService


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
    def __init__(self, change_type: str = "create"):
        self.proposals: dict[str, ChangeSet] = {}
        self.change_type = change_type

    async def propose(self, task_id: str, workspace_id: str, task: str, context: str) -> ChangeSet:
        path = "src/app.py"
        original = None
        if self.change_type == "modify":
            original, _ = self.workspace_service.read_file(workspace_id, path)
        proposal = ChangeSet(
            task_id=task_id,
            workspace_id=workspace_id,
            instruction=task,
            summary="Offline edit proposal",
            changes=[ProposedChange(path=path, change_type=self.change_type, original_hash=content_hash(original) if original is not None else None, proposed_content="print('ok')\n")],
            model_used="mock",
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            latency_ms=1,
        )
        self.proposals[task_id] = proposal
        return proposal

    @property
    def workspace_service(self) -> WorkspaceService:
        return self._workspace_service

    def register(self, proposal: ChangeSet) -> None:
        self.proposals[proposal.task_id] = proposal


class EmptyEdit(FakeEdit):
    async def propose(self, task_id: str, workspace_id: str, task: str, context: str) -> ChangeSet:
        proposal = ChangeSet(
            task_id=task_id,
            workspace_id=workspace_id,
            instruction=task,
            summary="No changes returned by the scripted model.",
            changes=[],
            model_used="mock",
            usage={},
            latency_ms=1,
        )
        self.proposals[task_id] = proposal
        return proposal


EXACT_EXPENSE_PROMPT = (
    "Is khali folder mein Python ka ek simple Expense Tracker banao. Sirf standard library use karo. "
    "Files: 1. models.py: Expense dataclass (id, title, amount, category, date) 2. storage.py: expenses.json "
    "mein save aur load. File na ho toh khali list. 3. service.py: add, list, delete, total, category-wise total. "
    "4. main.py: command line commands: add, list, delete, total 5. tests/test_service.py: unit tests, jo temporary "
    "file use karein. 6. README.md: chalane ka tarika aur amount 0 se bada hona chahiye, khali title allowed nahi, "
    "galat id par saaf error. Pehle plan dikhao. Approval ke baad files banao, phir tests chalao. Koi test fail ho "
    "to fix karke dobara test chalao. Aakhir mein batao kya bana aur test ka asli result kya aaya."
)


class ScriptedExpenseEdit(FakeEdit):
    contents = {
        "models.py": "from dataclasses import dataclass\n\n@dataclass\nclass Expense:\n    id: int\n    title: str\n    amount: float\n    category: str\n    date: str\n",
        "storage.py": "import json\nfrom pathlib import Path\n\ndef save_expenses(expenses, path):\n    Path(path).write_text(json.dumps([item.__dict__ for item in expenses]), encoding='utf-8')\n\ndef load_expenses(path):\n    target = Path(path)\n    if not target.exists():\n        return []\n    return json.loads(target.read_text(encoding='utf-8'))\n",
        "service.py": "from models import Expense\n\nclass ExpenseService:\n    def __init__(self):\n        self.items = []\n\n    def add(self, title, amount, category, date):\n        if not title.strip():\n            raise ValueError('title cannot be empty')\n        if amount <= 0:\n            raise ValueError('amount must be greater than zero')\n        item = Expense(len(self.items) + 1, title, amount, category, date)\n        self.items.append(item)\n        return item\n\n    def list(self):\n        return list(self.items)\n\n    def delete(self, item_id):\n        for index, item in enumerate(self.items):\n            if item.id == item_id:\n                return self.items.pop(index)\n        raise KeyError(f'unknown expense id: {item_id}')\n\n    def total(self):\n        return sum(item.amount for item in self.items)\n\n    def category_total(self, category):\n        return sum(item.amount for item in self.items if item.category == category)\n",
        "main.py": "from service import ExpenseService\n\nif __name__ == '__main__':\n    print('Expense Tracker')\n",
        "tests/test_service.py": "from service import ExpenseService\n\ndef test_expense_operations():\n    service = ExpenseService()\n    service.add('Lunch', 10, 'food', '2026-12-29')\n    service.add('Book', 20, 'study', '2026-12-29')\n    assert service.total() == 30\n    assert service.category_total('food') == 10\n    assert service.delete(1).title == 'Lunch'\n\ndef test_validation():\n    service = ExpenseService()\n    try:\n        service.add('', 10, 'food', '2026-12-29')\n    except ValueError:\n        pass\n    else:\n        raise AssertionError('empty title should fail')\n",
        "README.md": "# Expense Tracker\n\nRun `python main.py`. Amounts must be greater than zero and titles cannot be empty.\n",
    }

    async def propose(self, task_id: str, workspace_id: str, task: str, context: str) -> ChangeSet:
        changes = [
            ProposedChange(path=path, change_type="create", proposed_content=content)
            for path, content in self.contents.items()
            if path in task
        ]
        proposal = ChangeSet(
            task_id=task_id, workspace_id=workspace_id, instruction=task,
            summary=f"Scripted proposal for {len(changes)} Expense Tracker file(s).",
            changes=changes, model_used="scripted-model", usage={}, latency_ms=1,
        )
        self.proposals[task_id] = proposal
        return proposal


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


def service_for(tmp_path, plan: AgentPlan, edit: FakeEdit | None = None) -> tuple[AgentExecutionService, AgentExecutionStore, WorkspaceService]:
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    plan.workspace_id = workspace_id
    planning = FakePlanning(plan)
    store = AgentExecutionStore(tmp_path / "executions.sqlite3")
    edit = edit or FakeEdit()
    edit._workspace_service = workspace
    service = AgentExecutionService(workspace, FakeContext(), planning, FakeLoop(), edit, store)
    return service, store, workspace


async def wait_for(service: AgentExecutionService, execution_id: str, status: str, *, attempts: int = 100) -> ExecutionRecord:
    for _ in range(attempts):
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
async def test_empty_batch_proposal_fails_the_step_and_never_completes_execution(tmp_path):
    plan = make_plan("placeholder")
    plan.steps[1].file_paths = ["src/app.py"]
    service, _, workspace = service_for(tmp_path, plan, edit=EmptyEdit())
    workspace_id = next(iter(workspace._workspaces))
    record = await service.start("plan-1", workspace_id, None)
    failed = await wait_for(service, record.execution_id, "FAILED")

    assert failed.status == "FAILED"
    assert failed.steps[1].status == "FAILED"
    assert "no changes" in (failed.steps[1].error or "").lower()
    assert failed.status != "COMPLETED"
    service.close()


@pytest.mark.asyncio
async def test_agent_loop_execution_resumes_after_approved_file_proposal(tmp_path, caplog):
    caplog.set_level("INFO", logger="backend.services.agent_execution_service")
    gateway = ModelGateway(
        MockProvider(scripted_responses=[
            {"tool_calls": [{"id": "create-a", "type": "function", "function": {"name": "create_file", "arguments": '{"path":"a.py","content":"VALUE = 1\\n"}'}}]},
            {"tool_calls": [{"id": "finish-a", "type": "function", "function": {"name": "finish", "arguments": '{"summary":"First file staged."}'}}]},
            {"tool_calls": [{"id": "create-b", "type": "function", "function": {"name": "create_file", "arguments": '{"path":"b.py","content":"VALUE = 2\\n"}'}}]},
            {"tool_calls": [{"id": "finish-b", "type": "function", "function": {"name": "finish", "arguments": '{"summary":"Second file staged."}'}}]},
        ]),
        settings=Settings(model_provider="groq", model_max_retries=0),
    )
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    plan = make_plan(workspace_id)
    planning = FakePlanning(plan)
    edit = EditService(gateway, workspace)
    loop = AgentLoop(gateway, workspace, edit, run_store=RunStore(tmp_path / "agent-loop-runs.sqlite3"))
    store = AgentExecutionStore(tmp_path / "agent-loop-executions.sqlite3")
    checkpoints = CheckpointService(workspace, tmp_path / "agent-loop-checkpoints.json")
    service = AgentExecutionService(
        workspace, FakeContext(), planning, loop, edit, store,
        checkpoint_service=checkpoints, execution_engine="agent_loop",
    )

    record = await service.start(plan.plan_id, workspace_id, None)
    first_waiting = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    first_step = first_waiting.steps[0]
    first_proposal = next(item for item in edit.proposals.values() if item.change_set_id == first_step.proposal_id)
    assert [item.path for item in first_proposal.changes] == ["a.py"]
    assert not (tmp_path / "a.py").exists()

    checkpoints.apply(workspace_id, first_proposal.changes, task_id=record.execution_id)
    for change in first_proposal.changes:
        change.status = "applied"
    first_proposal.status = "applied"
    edit.register(first_proposal)
    await service.on_edit_decision(first_proposal, True)

    second_waiting = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    second_step = second_waiting.steps[0]
    second_proposal = next(item for item in edit.proposals.values() if item.change_set_id == second_step.proposal_id)
    assert [item.path for item in second_proposal.changes] == ["b.py"]
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (tmp_path / "b.py").exists()
    assert second_waiting.execution_engine == "agent_loop"
    assert any("resuming the same loop" in item for item in second_waiting.logs)
    assert f"execution_id={record.execution_id}" in caplog.text
    assert "engine=agent_loop" in caplog.text
    checkpoints.apply(workspace_id, second_proposal.changes, task_id=record.execution_id)
    for change in second_proposal.changes:
        change.status = "applied"
    second_proposal.status = "applied"
    edit.register(second_proposal)
    await service.on_edit_decision(second_proposal, True)
    completed = await wait_for(service, record.execution_id, "COMPLETED")
    assert completed.steps[0].output_summary.startswith("Files changed:")
    assert "a.py" in completed.steps[0].output_summary
    assert "b.py" in completed.steps[0].output_summary
    service.close()


@pytest.mark.asyncio
async def test_running_or_waiting_steps_cannot_be_reported_completed(tmp_path):
    service, store, workspace = service_for(tmp_path, make_plan("placeholder"))
    workspace_id = next(iter(workspace._workspaces))
    record = ExecutionRecord(
        plan_id="plan-1", task_id="task-1", workspace_id=workspace_id,
        plan_revision=1, plan_content_hash="a" * 64, original_request="x",
        status="RUNNING", current_step_id="edit",
        steps=[
            ExecutionStep(step_id="review", plan_id="plan-1", title="Review", description="Review", status="COMPLETED"),
            ExecutionStep(step_id="edit", plan_id="plan-1", title="Batch 1", description="Batch", status="RUNNING", dependencies=["review"]),
            ExecutionStep(step_id="later", plan_id="plan-1", title="Batch 2", description="Batch", status="BLOCKED", dependencies=["edit"], error="Waiting for a dependency to complete."),
        ],
    )
    store.save(record)
    await service._run(record.execution_id)

    current = store.get(record.execution_id)
    assert current is not None
    assert current.status == "RUNNING"
    assert current.status != "COMPLETED"
    service.close()


@pytest.mark.asyncio
async def test_exact_expense_tracker_prompt_runs_batches_then_approved_tests(tmp_path):
    """End-to-end scripted-model coverage for the real multi-file workflow."""
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    explicit = PlanningService._explicit_paths(EXACT_EXPENSE_PROMPT)
    proposed = PlanningService._new_file_candidates(explicit, [])
    decision = IntentDecision(
        intent="multi_step_task", task_kind="feature_implementation",
        reason="scripted exact-prompt fixture", language="hinglish",
    )
    now = datetime.now(timezone.utc)
    plan = AgentPlan(
        plan_id="expense-plan", task_id="expense-task", workspace_id=workspace_id,
        workspace_path=str(tmp_path), conversation_id="expense-conversation",
        original_request=EXACT_EXPENSE_PROMPT, objective="Build an expense tracker",
        status="APPROVED_PENDING_EXECUTION", created_at=now, updated_at=now,
        content_hash="b" * 64, proposed_files=proposed,
        steps=PlanningService._steps(EXACT_EXPENSE_PROMPT, decision, [], explicit, proposed),
    )
    assert len(plan.steps) == 6
    assert [step.proposed_operation for step in plan.steps[2:5]] == ["modify", "modify", "modify"]
    assert plan.steps[-1].tool_id == "project_tests"

    edit = ScriptedExpenseEdit()
    edit._workspace_service = workspace
    store = AgentExecutionStore(tmp_path / "expense-executions.sqlite3")
    service = AgentExecutionService(
        workspace, FakeContext(), FakePlanning(plan), FakeLoop(), edit, store,
    )
    checkpoint = CheckpointService(workspace, tmp_path / "expense-checkpoints.json")

    async def approve_file_proposal(record: ExecutionRecord) -> ExecutionRecord:
        step = next(item for item in record.steps if item.status == "WAITING_FOR_APPROVAL" and item.proposal_id)
        proposal = next(item for item in edit.proposals.values() if item.change_set_id == step.proposal_id)
        checkpoint.apply(workspace_id, proposal.changes, task_id=record.execution_id)
        for change in proposal.changes:
            change.status = "applied"
        proposal.status = "applied"
        await service.on_edit_decision(proposal, True)
        return await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")

    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    record = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    approved_batches = 0
    while approved_batches < 3:
        step = next(item for item in record.steps if item.status == "WAITING_FOR_APPROVAL")
        assert step.proposal_id, "each implementation batch must expose a file proposal"
        record = await approve_file_proposal(record)
        approved_batches += 1

    verification_step = next(item for item in record.steps if item.title == "Define verification")
    assert verification_step.status == "WAITING_FOR_APPROVAL"
    command = record.commands[-1]
    assert command.tool_id == "project_tests"
    assert command.approval_state == "PENDING"
    assert all((tmp_path / path).is_file() for path in ScriptedExpenseEdit.contents)

    await service.approve_command(
        command.command_id,
        CommandApprovalRequest(
            workspace_id=workspace_id,
            conversation_id=plan.conversation_id,
            payload_hash=command.payload_hash,
        ),
    )
    completed = await wait_for(service, record.execution_id, "COMPLETED", attempts=1000)
    assert completed.steps[-1].status == "COMPLETED"
    assert completed.commands[-1].execution_state == "COMPLETED"
    assert "passed" in completed.commands[-1].stdout.lower() or "passed" in completed.commands[-1].stderr.lower()
    service.close()


@pytest.mark.asyncio
async def test_agent_loop_command_waits_for_approval_then_resumes_with_output(tmp_path):
    (tmp_path / "main.py").write_text("print('scripted command output')\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    plan = make_plan(workspace_id)
    plan.plan_id = "agent-loop-command-plan"
    plan.conversation_id = "agent-loop-command-conversation"
    provider = MockProvider(
        scripted_responses=[
            {"tool_calls": [{"id": "run-1", "type": "function", "function": {"name": "run_command", "arguments": json.dumps({"command": [sys.executable, "main.py"]})}}]},
            {"tool_calls": [{"id": "edit-1", "type": "function", "function": {"name": "edit_file", "arguments": json.dumps({"path": "main.py", "old_str": "scripted command output", "new_str": "continued after command output"})}}]},
            {"tool_calls": [{"id": "finish-1", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"summary": "Command output received and follow-up staged."})}}]},
        ]
    )
    gateway = ModelGateway(provider, settings=Settings(model_provider="groq", model_max_retries=0))
    run_store = RunStore(tmp_path / "agent-loop-runs.sqlite3")
    edit = EditService(gateway, workspace)
    loop = AgentLoop(gateway, workspace, edit, run_store=run_store)
    store = AgentExecutionStore(tmp_path / "agent-loop-executions.sqlite3")
    service = AgentExecutionService(
        workspace,
        FakeContext(),
        FakePlanning(plan),
        loop,
        edit,
        store,
        execution_engine="agent_loop",
    )

    record = await service.start(plan.plan_id, workspace_id, plan.conversation_id)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    assert len(waiting.commands) == 1
    command = waiting.commands[0]
    assert command.tool_id == "agent_loop_command"
    assert command.approval_state == "PENDING"
    assert command.execution_state == "NOT_STARTED"

    await service.approve_command(
        command.command_id,
        CommandApprovalRequest(
            workspace_id=workspace_id,
            conversation_id=plan.conversation_id,
            payload_hash=command.payload_hash,
        ),
    )
    resumed = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL", attempts=500)
    assert resumed.commands[0].execution_state == "COMPLETED"
    assert "scripted command output" in resumed.commands[0].stdout
    assert resumed.steps[0].proposal_id
    assert len(provider.calls) == 3
    assert any(
        "Approved AgentLoop command result" in str(item.get("content", ""))
        for item in provider.calls[1].messages
        if item.get("role") == "user"
    )
    messages = [item["message"] for item in run_store.messages(record.execution_id)]
    assert any("Approved AgentLoop command result" in str(item.get("content", "")) for item in messages if item.get("role") == "user")
    service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement_mode", ["appears", "changes"])
async def test_pending_execution_rejects_stale_edit_at_same_workspace_path(tmp_path, replacement_mode):
    (tmp_path / "src").mkdir()
    if replacement_mode == "changes":
        (tmp_path / "src" / "app.py").write_text("print('old')\n", encoding="utf-8")
    edit = FakeEdit("modify" if replacement_mode == "changes" else "create")
    service, _, workspace = service_for(tmp_path, make_plan("placeholder"), edit=edit)
    workspace_id = next(iter(workspace._workspaces))
    record = await service.start("plan-1", workspace_id, None)
    waiting = await wait_for(service, record.execution_id, "WAITING_FOR_APPROVAL")
    proposal = service.edit_service.proposals[f"{record.execution_id}:edit"]
    if replacement_mode == "appears":
        (tmp_path / "src" / "app.py").write_text("external replacement\n", encoding="utf-8")
    else:
        (tmp_path / "src" / "app.py").write_text("external change\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="changed|exists") as error:
        CheckpointService(workspace, tmp_path / f"{replacement_mode}-checkpoints.json").apply(workspace_id, proposal.changes, task_id=record.execution_id)
    assert error.value.code == "stale_change"
    assert service.store.get(record.execution_id).status == "WAITING_FOR_APPROVAL"
    service.close()


def test_workspace_identity_fallback_is_reloaded_after_primary_becomes_writable(tmp_path, monkeypatch):
    primary = tmp_path / "localappdata" / "Mantis" / "workspace-identities.json"
    fallback = tmp_path / "temp" / "Mantis" / "workspace-identities.json"
    monkeypatch.setattr(WorkspaceService, "_fallback_identity_path", staticmethod(lambda: fallback))
    first = WorkspaceService(identity_path=primary)
    original_write = first._write_workspace_identities

    def primary_unavailable(path):
        if path == primary:
            raise OSError("LocalAppData unavailable")
        return original_write(path)

    monkeypatch.setattr(first, "_write_workspace_identities", primary_unavailable)
    workspace_id, _ = first.open_workspace(str(tmp_path), trusted=True)
    assert fallback.is_file()

    second = WorkspaceService(identity_path=primary)
    restored, _ = second.open_workspace(str(tmp_path))
    assert restored == workspace_id

    # Primary is writable again. Saving another workspace migrates the full
    # loaded mapping to primary, and a later restart must still reuse the ID.
    another = tmp_path / "another"
    another.mkdir()
    second.open_workspace(str(another), trusted=True)
    third = WorkspaceService(identity_path=primary)
    restored_again, _ = third.open_workspace(str(tmp_path))
    assert restored_again == workspace_id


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


def test_execution_scope_rebinds_same_path_after_restart_but_rejects_other_path(tmp_path):
    identity_path = tmp_path / "workspace-identities.json"
    execution_db = tmp_path / "executions.sqlite3"
    conversation_id = "restart-conversation"
    first_app = create_app(
        settings=Settings(model_max_retries=0),
        gateway=ModelGateway(MockProvider(), settings=Settings(model_max_retries=0)),
        agent_execution_db_path=execution_db,
        workspace_identity_path=identity_path,
    )
    with TestClient(first_app, headers={"Origin": "http://127.0.0.1:5173", "X-Development-Token": first_app.state.session_token}) as first:
        opened = first.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path), "trusted": True})
        original_workspace_id = opened.json()["workspace_id"]
        record = ExecutionRecord(
            execution_id="restart-execution",
            plan_id="restart-plan",
            task_id="restart-task",
            workspace_id=original_workspace_id,
            workspace_path=str(tmp_path),
            conversation_id=conversation_id,
            plan_revision=1,
            plan_content_hash="a" * 64,
            original_request="Resume the persisted execution",
            status="PAUSED",
            steps=[],
        )
        first.app.state.agent_execution_store.save(record)

    other_path = tmp_path / "other-workspace"
    other_path.mkdir()
    restarted_app = create_app(
        settings=Settings(model_max_retries=0),
        gateway=ModelGateway(MockProvider(), settings=Settings(model_max_retries=0)),
        agent_execution_db_path=execution_db,
        workspace_identity_path=identity_path,
    )
    with TestClient(restarted_app, headers={"Origin": "http://127.0.0.1:5173", "X-Development-Token": restarted_app.state.session_token}) as restarted:
        same = restarted.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path), "trusted": True})
        restored_workspace_id = same.json()["workspace_id"]
        assert restored_workspace_id == original_workspace_id
        resumed = restarted.post(
            "/api/v1/development/executions/restart-execution/resume",
            json={"workspace_id": restored_workspace_id, "conversation_id": conversation_id},
        )
        assert resumed.status_code == 200, resumed.text

        different = restarted.post("/api/v1/development/workspaces/open", json={"workspace_path": str(other_path), "trusted": True})
        different_workspace_id = different.json()["workspace_id"]
        denied = restarted.get(
            "/api/v1/development/executions/restart-execution",
            params={"workspace_id": different_workspace_id, "conversation_id": conversation_id},
        )
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "execution_scope_mismatch"
