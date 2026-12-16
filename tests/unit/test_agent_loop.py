import asyncio
import json

import pytest

from backend.core.config import Settings, get_model_catalog
from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.providers.base_provider import BaseProvider
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop, MAX_PROMPT_CHARS, MAX_STEPS
from backend.services.agent_service import AgentService
from backend.services.agent_task_store import AgentTaskStore
from backend.services.edit_service import EditService
from backend.services.workspace_service import WorkspaceService


def tool_call(call_id: str, name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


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
    service = AgentService(gateway, workspace, EditService(gateway, workspace), task_store=AgentTaskStore(tmp_path / "tasks.sqlite3"))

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
        {"tool_calls": [tool_call(f"list-{index}", "list_files", {})]}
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
    service = AgentService(gateway, workspace, EditService(gateway, workspace), task_store=AgentTaskStore(tmp_path / "tasks.sqlite3"))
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
    service = AgentService(gateway, workspace, EditService(gateway, workspace), task_store=AgentTaskStore(tmp_path / "tasks.sqlite3"))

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
    service = AgentService(gateway, workspace, EditService(gateway, workspace), task_store=AgentTaskStore(tmp_path / "tasks.sqlite3"))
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
    service = AgentService(gateway, workspace, EditService(gateway, workspace), task_store=AgentTaskStore(tmp_path / "tasks.sqlite3"))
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


def test_agent_loop_compacts_old_tool_transcripts():
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "task"},
    ]
    for index in range(8):
        messages.append(
            {
                "role": "assistant",
                "tool_calls": [tool_call(f"read-{index}", "read_file", {"path": f"file-{index}.py"})],
            }
        )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": f"read-{index}",
                "content": "x" * 5_000,
            }
        )

    compacted = AgentLoop._compact_messages(messages)
    prompt_chars = sum(len(str(message.get("content", ""))) for message in compacted)

    assert prompt_chars <= MAX_PROMPT_CHARS
    assert any("Earlier agent activity" in message.get("content", "") for message in compacted)
    assert compacted[-4]["tool_calls"][0]["id"] == "read-6"
    assert compacted[-1]["tool_call_id"] == "read-7"
