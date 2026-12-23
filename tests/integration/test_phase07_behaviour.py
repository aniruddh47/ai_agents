from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.agents.development.router import IntentRouter
from backend.core.config import Settings, get_model_catalog
from backend.core.exceptions import ProviderError
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop
from backend.services.error_policy import classify_execution_error
from backend.services.edit_service import EditService
from backend.services.model_router import TaskComplexityRouter
from backend.services.workspace_service import WorkspaceService


SCENARIOS = json.loads((Path(__file__).parents[1] / "evals" / "phase07_behaviour_scenarios.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", SCENARIOS, ids=[item["id"] for item in SCENARIOS])
async def test_phase07_intent_behaviour_scenarios(scenario):
    router = IntentRouter(ModelGateway(MockProvider(), settings=Settings(model_max_retries=0), catalog=get_model_catalog()))
    decision = await router.classify(scenario["message"], use_model=False)
    assert decision.intent == scenario["intent"], decision.model_dump()


@pytest.mark.asyncio
async def test_phase07_intent_metadata_preserves_constraints_and_followups():
    router = IntentRouter()
    hinglish = await router.classify("Ye code kya karta hai?")
    assert hinglish.task_kind == "project_analysis"
    assert hinglish.language == "hinglish"
    assert hinglish.read_only is True

    ui = await router.classify("Sirf UI change karo.")
    assert ui.scope == "frontend"
    assert ui.intent == "small_edit"

    correction = await router.classify("Actually, backend ko mat badlo.", [{"role": "user", "content": "Implement the feature"}])
    assert correction.task_kind == "user_correction"
    assert correction.scope == "frontend"
    assert correction.requires_context is True

    follow_up = await router.classify("Ab implement karo.", [{"role": "user", "content": "Analyze login"}])
    assert follow_up.control == "follow_up"
    assert follow_up.requires_context is True


@pytest.mark.parametrize(
    ("requested", "task", "metadata", "selected", "approval"),
    [
        ("auto", "Explain this function", {}, "haiku", False),
        ("auto", "Add a profile component", {}, "sonnet", False),
        ("auto", "Design a complex architecture migration", {}, "sonnet", True),
        ("auto", "Fix the issue", {"previous_failures": 2}, "sonnet", True),
        ("auto", "Update a feature", {"affected_files": 9}, "sonnet", True),
        ("haiku", "Implement a large feature", {}, "haiku", False),
        ("sonnet", "Explain this", {}, "sonnet", False),
        ("opus", "Investigate", {}, "opus", True),
    ],
)
def test_phase07_model_routing_is_deterministic(requested, task, metadata, selected, approval):
    decision = TaskComplexityRouter().route(requested, task, context_metadata=metadata)
    assert decision.selected == selected
    assert decision.opus_requires_approval is approval


@pytest.mark.parametrize(
    ("message", "category", "retryable"),
    [
        ("invalid tool arguments", "tool_error", True),
        ("file not found", "file_error", True),
        ("permission denied by approval", "permission_error", False),
        ("SyntaxError in module", "compilation_error", True),
        ("pytest test failed", "test_failure", True),
        ("ModuleNotFoundError: package", "dependency_error", False),
        ("Traceback runtime exception", "runtime_error", True),
        ("provider network unavailable", "network_error", True),
        ("unknown failure", "tool_error", True),
    ],
)
def test_phase07_error_policy_is_bounded(message, category, retryable):
    policy = classify_execution_error(message, operation="command" if "runtime" in message else "tool")
    assert policy.category == category
    assert policy.retryable is retryable
    assert policy.max_attempts <= 2


def test_phase07_tool_prioritization_and_read_only_permissions(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0), catalog=get_model_catalog())
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    read_names = [item["function"]["name"] for item in loop._select_tools("Explain the login bug", False)]
    assert read_names[:3] == ["search_code", "search_symbols", "read_file"]
    assert "edit_file" not in read_names
    assert "run_command" not in read_names


def test_phase07_read_results_are_cached_until_the_file_changes(tmp_path):
    (tmp_path / "main.py").write_text("value = 1\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0), catalog=get_model_catalog())
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    cache: dict[str, dict] = {}
    staged: dict[str, dict] = {}
    first = loop._dispatch(workspace_id, staged, "read_file", {"path": "main.py"}, [], read_cache=cache)
    second = loop._dispatch(workspace_id, staged, "read_file", {"path": "main.py"}, [], read_cache=cache)
    assert first["content"] == second["content"]
    assert second["cached"] is True
    loop._dispatch(workspace_id, staged, "edit_file", {"path": "main.py", "old_str": "value = 1", "new_str": "value = 2"}, [], read_cache=cache)
    refreshed = loop._dispatch(workspace_id, staged, "read_file", {"path": "main.py"}, [], read_cache=cache)
    assert refreshed.get("cached", False) is not True
    assert "value = 2" in refreshed["content"]


def test_phase07_read_results_redact_secret_values_before_model_context(tmp_path):
    (tmp_path / "config.py").write_text("API_KEY = gsk_synthetic_secret_value\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0), catalog=get_model_catalog())
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace))
    result = loop._dispatch(workspace_id, {}, "read_file", {"path": "config.py"}, [])
    assert "gsk_synthetic_secret_value" not in result["content"]
    assert "[redacted]" in result["content"]


def test_phase07_error_policy_does_not_escalate_models():
    policy = classify_execution_error(ProviderError("network unavailable", code="network_unavailable", category="network"), operation="model")
    assert policy.category == "network_error"
    assert "model" not in policy.escalate.lower() or "tier" not in policy.escalate.lower()
