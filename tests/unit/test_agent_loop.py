import asyncio
import json

import pytest

from backend.core.config import Settings, get_model_catalog
from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.providers.base_provider import BaseProvider
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop, MAX_STEPS, _bounded_agent_messages
from backend.services.agent_service import AgentService
from backend.services.agent_task_store import AgentTaskStore
from backend.services.edit_service import EditService
from backend.services.run_store import RunStore
from backend.services.workspace_service import WorkspaceService


def tool_call(call_id: str, name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def test_bounded_agent_messages_keeps_tool_results_within_the_request_budget():
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "task and context " + "x" * 9_000},
        {"role": "assistant", "content": None, "tool_calls": [tool_call("read-1", "read_file", {"path": "app.py"})]},
        {"role": "tool", "tool_call_id": "read-1", "content": "source " + "y" * 8_000},
    ]

    bounded = _bounded_agent_messages(messages)

    assert len(bounded[1]["content"]) == 2_500
    assert bounded[2]["tool_calls"][0]["id"] == bounded[3]["tool_call_id"]
    assert len(json.dumps(bounded[2:], ensure_ascii=False)) < 2_600


@pytest.mark.asyncio
async def test_active_file_task_resolves_target_from_attached_file_context(tmp_path):
    gateway, provider = gateway_for([{"tool_calls": [tool_call("finish-target", "finish", {"summary": "Reviewed the active file."})]}])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))

    await loop.run(
        task_id="active-file-target", workspace_id=workspace_id,
        task="Refactor the selected code in the active file.",
        context="FILE: .mantis/launch.json\n{\\\"configurations\\\": []}",
        progress=[], is_cancelled=lambda: False,
    )

    prompt = provider.calls[0].messages[1]["content"]
    assert "Target resolution: The active or selected target is `.mantis/launch.json`" in prompt
    assert "do not ask the user which file they mean" in prompt


@pytest.mark.asyncio
async def test_active_file_task_does_not_pause_to_ask_which_file(tmp_path):
    gateway, provider = gateway_for([
        {"tool_calls": [tool_call("ask-target", "ask_user", {"question": "Which file would you like me to refactor?"})]},
        {"tool_calls": [tool_call("finish-target", "finish", {"summary": "Refactored the active file."})]},
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))

    result = await loop.run(
        task_id="active-file-no-clarification", workspace_id=workspace_id,
        task="Refactor the selected code in the active file.",
        context="FILE: .mantis/launch.json\n{\"configurations\": []}",
        progress=[], is_cancelled=lambda: False,
    )

    assert result.pending_question is None
    assert len(provider.calls) == 2
    assert "Continue with that file" in provider.calls[1].messages[-1]["content"]


def gateway_for(scripted_responses: list[dict[str, object]]) -> tuple[ModelGateway, MockProvider]:
    provider = MockProvider(scripted_responses=scripted_responses)
    gateway = ModelGateway(
        provider,
        settings=Settings(model_provider="groq", model_max_retries=0),
        catalog=get_model_catalog(),
    )
    return gateway, provider


async def wait_for_status(service: AgentService, task_id: str, status: str) -> object:
    for _ in range(200):
        result = service.get(task_id)
        if result is not None and result.status == status:
            return result
        await asyncio.sleep(0.01)
    raise AssertionError(f"Agent did not reach {status}: {service.get(task_id)}")


def agent_service_for(tmp_path, gateway: ModelGateway, workspace: WorkspaceService) -> AgentService:
    return AgentService(
        gateway,
        workspace,
        EditService(gateway, workspace),
        task_store=AgentTaskStore(tmp_path / "agent-tasks.sqlite3"),
        run_store=RunStore(tmp_path / "runs.sqlite3"),
    )


@pytest.mark.asyncio
async def test_agent_stages_edit_and_reaches_pending_approval(tmp_path):
    file_path = tmp_path / "main.py"
    original = "def answer():\n    return 1\n"
    file_path.write_text(original, encoding="utf-8")
    gateway, _ = gateway_for([
        {
            "tool_calls": [tool_call("edit-1", "edit_file", {
                "path": "main.py",
                "old_str": "return 1",
                "new_str": "return 2",
            })]
        },
        {
            "tool_calls": [tool_call("finish-1", "finish", {"summary": "Updated the answer."})]
        },
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = agent_service_for(tmp_path, gateway, workspace)

    started = await service.start("agent-test", workspace_id, "Update the answer", "")
    assert started.status == "running"
    result = await wait_for_status(service, "agent-test", "pending_approval")

    assert result.changes is not None
    assert len(result.changes.changes) == 1
    assert result.changes.changes[0].change_type == "modify"
    assert file_path.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_missing_old_text_returns_tool_error_and_stages_nothing(tmp_path):
    (tmp_path / "main.py").write_text("return 1\n", encoding="utf-8")
    gateway, provider = gateway_for([
        {"tool_calls": [tool_call("edit-1", "edit_file", {
            "path": "main.py", "old_str": "missing", "new_str": "changed",
        })]},
        {"tool_calls": [tool_call("finish-1", "finish", {"summary": "No change."})]},
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))

    result = await loop.run(
        task_id="missing-old",
        workspace_id=workspace_id,
        task="Edit the file",
        context="",
        progress=[],
        is_cancelled=lambda: False,
    )

    assert result.change_set is None
    assert "old_str not found" in provider.calls[1].messages[-1]["content"]


@pytest.mark.asyncio
async def test_invalid_python_edit_is_rejected(tmp_path):
    (tmp_path / "main.py").write_text("return 1\n", encoding="utf-8")
    gateway, provider = gateway_for([
        {"tool_calls": [tool_call("edit-1", "edit_file", {
            "path": "main.py", "old_str": "return 1", "new_str": "return (",
        })]},
        {"tool_calls": [tool_call("finish-1", "finish", {"summary": "No change."})]},
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))

    result = await loop.run(
        task_id="invalid-python",
        workspace_id=workspace_id,
        task="Break the file",
        context="",
        progress=[],
        is_cancelled=lambda: False,
    )

    assert result.change_set is None
    assert "valid" in provider.calls[1].messages[-1]["content"]


@pytest.mark.asyncio
async def test_unsafe_paths_are_rejected_without_staging(tmp_path):
    (tmp_path / "main.py").write_text("return 1\n", encoding="utf-8")
    gateway, _ = gateway_for([])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))

    for path in ("../x.py", ".env"):
        staged: dict[str, dict[str, str]] = {}
        result = loop._dispatch(
            workspace_id,
            staged,
            "edit_file",
            {"path": path, "old_str": "x", "new_str": "y"},
            [],
        )
        assert "error" in result
        assert staged == {}


@pytest.mark.asyncio
async def test_agent_stops_at_max_steps_without_finish(tmp_path):
    gateway, provider = gateway_for([
        {"tool_calls": [tool_call(f"search-{index}", "search_code", {"query": f"unique-{index}"})]}
        for index in range(MAX_STEPS)
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    progress: list[str] = []

    result = await loop.run(
        task_id="step-limit",
        workspace_id=workspace_id,
        task="Explore forever",
        context="",
        progress=progress,
        is_cancelled=lambda: False,
    )

    assert result.change_set is None
    assert len(provider.calls) == MAX_STEPS
    assert "Step limit reached" in progress


@pytest.mark.asyncio
async def test_agent_stops_at_persisted_budget(tmp_path):
    gateway, provider = gateway_for([
        {"tool_calls": [tool_call(f"list-{index}", "list_files", {})]}
        for index in range(5)
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    progress: list[str] = []

    result = await loop.run(
        task_id="budget-limit",
        workspace_id=workspace_id,
        task="Explore",
        context="",
        progress=progress,
        is_cancelled=lambda: False,
        budgets={"max_steps": 2, "max_tool_calls": 10},
    )

    assert len(provider.calls) == 2
    assert result.budget_reason == "Maximum step budget reached (2)."
    assert any("Budget stopped" in item for item in progress)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("budgets", "responses", "expected"),
    [
        ({"max_steps": 1}, [{"tool_calls": [tool_call("list-1", "list_files", {})]}], "step"),
        ({"max_tokens": 1}, [{"tool_calls": [tool_call("list-1", "list_files", {})]}], "token"),
        ({"max_wall_time_seconds": 0}, [{"tool_calls": [tool_call("list-1", "list_files", {})]}], "wall"),
        ({"max_tool_calls": 1}, [{"tool_calls": [tool_call("list-1", "list_files", {}), tool_call("list-2", "list_files", {})]}], "tool-call"),
        ({"max_repeated_failures": 1}, [{"tool_calls": [tool_call("edit-1", "edit_file", {"path": "main.py", "old_str": "missing", "new_str": "x"})]}], "repeated-failure"),
    ],
)
async def test_each_agent_budget_stops_with_a_clear_reason(tmp_path, budgets, responses, expected):
    (tmp_path / "main.py").write_text("print(1)\n", encoding="utf-8")
    gateway, _ = gateway_for(responses)
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    progress: list[str] = []
    result = await AgentLoop(gateway, workspace, EditService(gateway, workspace)).run(
        task_id=f"budget-{expected}", workspace_id=workspace_id, task="test budget", context="",
        progress=progress, is_cancelled=lambda: False, budgets=budgets,
    )
    assert result.budget_reason is not None
    assert expected in result.budget_reason.lower()
    assert any("Budget stopped" in item for item in progress)


def test_interrupted_staged_action_is_replayed_without_duplicate_staging(tmp_path):
    (tmp_path / "main.py").write_text("print(1)\n", encoding="utf-8")
    gateway, _ = gateway_for([])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    store = RunStore(tmp_path / "runs.sqlite3")
    store.save_state({"task_id": "crash-after-edit", "workspace_id": workspace_id, "workspace_path": str(tmp_path), "task": "edit", "status": "running"})
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace), run_store=store)
    staged: dict[str, dict[str, str]] = {}
    first = loop._dispatch(
        workspace_id, staged, "edit_file",
        {"path": "main.py", "old_str": "print(1)", "new_str": "print(2)"}, [],
        task_id="crash-after-edit", action_id="crash-after-edit:edit-1",
    )
    assert first["ok"] is True
    store.checkpoint("crash-after-edit", "tool:edit_file", 3, staged)

    replayed = loop._dispatch(
        workspace_id, dict(staged), "edit_file",
        {"path": "main.py", "old_str": "print(1)", "new_str": "print(2)"}, [],
        task_id="crash-after-edit", action_id="crash-after-edit:edit-1",
    )
    assert replayed["reconciled"] is True
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print(1)\n"


def test_interrupted_write_without_reconciliation_is_not_repeated(tmp_path):
    (tmp_path / "main.py").write_text("print(1)\n", encoding="utf-8")
    gateway, _ = gateway_for([])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    store = RunStore(tmp_path / "runs.sqlite3")
    store.save_state({"task_id": "crash-before-result", "workspace_id": workspace_id, "workspace_path": str(tmp_path), "task": "edit", "status": "running"})
    store.start_action("crash-before-result:edit-1", "crash-before-result", "edit_file", {"path": "main.py", "old_str": "print(1)", "new_str": "print(2)"})
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace), run_store=store)
    staged: dict[str, dict[str, str]] = {}
    result = loop._dispatch(
        workspace_id, staged, "edit_file",
        {"path": "main.py", "old_str": "print(1)", "new_str": "print(2)"}, [],
        task_id="crash-before-result", action_id="crash-before-result:edit-1",
    )
    assert "could not be reconciled" in result["error"]
    assert staged == {}
    assert store.actions("crash-before-result")[0]["status"] == "unknown"


@pytest.mark.asyncio
async def test_agent_stages_changes_and_pauses_for_explicit_command_approval(tmp_path):
    file_path = tmp_path / "main.py"
    original = "print('before')\n"
    file_path.write_text(original, encoding="utf-8")
    gateway, _ = gateway_for([
        {"tool_calls": [tool_call("edit-1", "edit_file", {"path": "main.py", "old_str": "before", "new_str": "after"})]},
        {"tool_calls": [tool_call("run-1", "run_command", {"command": ["python", "main.py"]})]},
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = agent_service_for(tmp_path, gateway, workspace)
    started = await service.start("command-agent", workspace_id, "Update and validate", "")
    assert started.status == "running"
    result = await wait_for_status(service, "command-agent", "pending_command")
    assert result.pending_command is not None
    assert result.pending_command.command == ["python", "main.py"]
    assert result.changes is not None
    assert file_path.read_text(encoding="utf-8") == original

    approved = await service.approve_command("command-agent")
    assert approved.status == "pending_approval"
    assert approved.command_result is not None
    assert "before" in approved.command_result.stdout


class BlockingProvider(BaseProvider):
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        self.started.set()
        await self.release.wait()
        return ProviderResponse(
            content="No changes.",
            model=request.model_id,
            usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        )


@pytest.mark.asyncio
async def test_cancel_during_run_sets_cancelled_status(tmp_path):
    provider = BlockingProvider()
    gateway = ModelGateway(
        provider,
        settings=Settings(model_provider="groq", model_max_retries=0),
        catalog=get_model_catalog(),
    )
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = agent_service_for(tmp_path, gateway, workspace)

    started = await service.start("cancel-test", workspace_id, "Wait", "")
    assert started.status == "running"
    await asyncio.wait_for(provider.started.wait(), timeout=1)

    cancelled = service.cancel("cancel-test")
    assert cancelled.status == "cancelled"
    provider.release.set()
    await asyncio.sleep(0.02)
    assert service.get("cancel-test").status == "cancelled"


@pytest.mark.asyncio
async def test_agent_can_pause_for_user_and_resume(tmp_path):
    gateway, _ = gateway_for([
        {"tool_calls": [tool_call("ask-1", "ask_user", {"question": "Which file?", "options": ["main.py"]})]},
        {"tool_calls": [tool_call("finish-1", "finish", {"summary": "Clarified."})]},
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = agent_service_for(tmp_path, gateway, workspace)
    await service.start("question-task", workspace_id, "Wait", "")
    # The deterministic test request is treated as a concrete task and the model asks for clarification.
    result = await wait_for_status(service, "question-task", "awaiting_user")
    assert result.question == "Which file?"
    resumed = await service.answer("question-task", "main.py")
    assert resumed.status == "running"
    assert (await wait_for_status(service, "question-task", "completed")).plan == "Clarified."


@pytest.mark.asyncio
async def test_multi_step_task_waits_for_plan_approval(tmp_path):
    gateway, _ = gateway_for([{"content": "done"}])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = agent_service_for(tmp_path, gateway, workspace)
    started = await service.start("plan-task", workspace_id, "Build a todo CLI app", "")
    assert started.status == "pending_plan"
    assert started.checklist
    approved = await service.approve_plan("plan-task")
    assert approved.status == "running"


@pytest.mark.asyncio
async def test_repeated_tool_calls_receive_change_approach_guidance(tmp_path):
    gateway, provider = gateway_for([
        {"tool_calls": [tool_call(f"list-{index}", "list_files", {})]}
        for index in range(MAX_STEPS)
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    result = await loop.run(task_id="repeat", workspace_id=workspace_id, task="Explore", context="", progress=[], is_cancelled=lambda: False)
    assert result.change_set is None
    assert any("change approach" in item.get("content", "") for call in provider.calls for item in call.messages)


def test_agent_rejects_proposal_when_file_changes_after_it_was_read(tmp_path):
    original = "def answer():\n    return 1\n"
    source = tmp_path / "main.py"
    source.write_text(original, encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    gateway, _ = gateway_for([])
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    staged: dict[str, dict[str, str]] = {}
    result = loop._edit(workspace_id, staged, "main.py", {"old_str": "return 1", "new_str": "return 2"}, [])
    assert result["ok"] is True

    source.write_text("def answer():\n    return 99\n", encoding="utf-8")
    change_set = loop._build_change_set(
        "stale-test", workspace_id, "Update answer", "Updated answer", staged,
        "mock", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        1, 0.0, [],
    )
    assert change_set is not None
    assert change_set.changes[0].validation_status == "invalid"
    assert "original_hash does not match" in change_set.changes[0].validation_errors[0]


@pytest.mark.asyncio
async def test_agent_result_reports_files_read_during_project_analysis(tmp_path):
    (tmp_path / "main.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    gateway, _ = gateway_for([
        {"tool_calls": [tool_call("read-1", "read_file", {"path": "main.py"})]},
        {"tool_calls": [tool_call("finish-1", "finish", {"summary": "Inspected the answer function."})]},
    ])
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))

    result = await loop.run(
        task_id="inspection-report", workspace_id=workspace_id, task="Explain answer", context="",
        progress=[], is_cancelled=lambda: False,
    )
    assert result.inspected_files == ["main.py"]
