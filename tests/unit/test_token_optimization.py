import json
import copy
from decimal import Decimal

import pytest

from backend.core.config import ModelProfile, Settings, get_model_catalog
from backend.core.schemas import ProviderRequest, TokenUsage
from backend.providers.anthropic_provider import AnthropicProvider
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop
from backend.services.code_index_service import CodeIndexService
from backend.services.context_service import ContextService
from backend.services.conversation_context import compact_conversation, compact_conversation_with_tokens, estimate_tokens
from backend.services.edit_service import EditService
from backend.services.optimization_metrics import OptimizationMetrics
from backend.services.spending_manager import SpendingManager
from backend.services.tool_output_compression import compact_tool_output
from backend.services.workspace_service import WorkspaceService


def test_compaction_preserves_system_task_and_complete_tool_round():
    messages = [
        {"role": "system", "content": "Keep system rules."},
        {"role": "user", "content": "Original task: fix login."},
        {"role": "assistant", "content": "Need inspect the auth code."},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "line 12: token validation failed"},
        {"role": "user", "content": "Now also preserve the regression test."},
    ]
    compacted = compact_conversation(messages, budget=180)
    assert compacted[0] == messages[0]
    assert compacted[-1] == messages[-1]
    assert any("Original task" in str(item.get("content")) for item in compacted)
    if any(item.get("tool_call_id") == "c1" for item in compacted):
        assert any(item.get("tool_calls") for item in compacted)


def test_compaction_leaves_unfittable_protected_request_intact():
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "x" * 1000}]
    assert compact_conversation(messages, budget=10) == messages


def test_compaction_returns_original_transcript_when_no_compaction_is_needed():
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "short question"}]
    assert compact_conversation(messages, budget=10_000) is messages
    compacted, token_count = compact_conversation_with_tokens(messages, budget=10_000)
    assert compacted is messages
    assert token_count == estimate_tokens(messages)


def test_token_estimator_counts_serialized_tool_schemas():
    messages = [{"role": "user", "content": "help"}]
    assert estimate_tokens(messages, [{"name": "read_file", "description": "read"}]) > estimate_tokens(messages)


def test_exact_duplicate_system_instructions_are_removed_without_losing_latest_task():
    system = {"role": "system", "content": "Security rules."}
    task = {"role": "user", "content": "Keep this requirement."}
    result = compact_conversation([system, dict(system), task], budget=1000)
    assert result == [system, task]


@pytest.mark.asyncio
async def test_context_bundle_owned_prompt_is_not_compacted_by_gateway():
    catalog = copy.deepcopy(get_model_catalog())
    catalog.profiles["sonnet"].context_capacity = 20_000
    catalog.profiles["sonnet"].max_output_tokens = 100
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=Settings(model_provider="groq", model_max_retries=0), catalog=catalog)
    messages = [
        {"role": "system", "content": "SYSTEM"},
        {"role": "user", "content": "history-marker " * 12_000},
        {"role": "user", "content": "request-marker"},
    ]
    await gateway.complete(
        messages,
        profile="sonnet",
        allow_fallback=False,
        limits={"context_bundle_owned": True, "task": "Explain"},
    )
    assert provider.calls[0].messages == messages


def test_structured_tool_compression_keeps_paths_diagnostics_and_valid_json():
    data = {"path": "src/auth.py", "total_lines": 800, "content": "\n".join(
        [*(f"{n}| ordinary" for n in range(1, 400)), "401| ERROR: token validation", *(f"{n}| tail" for n in range(402, 800))]
    )}
    compacted, _ = compact_tool_output("read_file", data, max_chars=2000)
    encoded = json.dumps(compacted)
    assert json.loads(encoded)["path"] == "src/auth.py"
    assert "401| ERROR" in compacted["content"]


def test_repeated_declaration_lines_do_not_bypass_structured_read_file_budget():
    lines = [f"{n}| def helper_{n}(token): return token is not None" for n in range(1, 721)]
    lines[360] = "361| def validate_access_token(token): return token.startswith('access-')"
    raw = {"path": "src/auth.py", "total_lines": 720, "staged": False, "content": "\n".join(lines)}
    compacted, stats = compact_tool_output("read_file", raw, max_chars=12_000, relevance="validate access token")
    serialized = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
    assert len(serialized) <= 12_000
    assert compacted["path"] == "src/auth.py"
    assert compacted["total_lines"] == 720
    assert "361| def validate_access_token" in compacted["content"]
    assert "lines omitted" in compacted["content"]
    assert stats["truncated_tokens"] > 0


@pytest.mark.asyncio
async def test_mock_provider_request_log_is_immutable_snapshot():
    provider = MockProvider()
    messages = [{"role": "user", "content": "original"}]
    await provider.complete(ProviderRequest(model_id="mock-model", messages=messages))
    messages.append({"role": "assistant", "content": "later mutation"})
    assert provider.calls[0].messages == [{"role": "user", "content": "original"}]


def test_optimization_metrics_report_token_increases_as_negative_savings():
    metrics = OptimizationMetrics()
    before = [{"role": "user", "content": "short"}]
    after = [{"role": "user", "content": "short " + "extra context " * 30}]
    metrics.record_model_request(before, after, workspace_id="w", session_id="s")
    metrics.record_tool_output({"content": "short"}, {"content": "long " * 80}, workspace_id="w", session_id="s")
    snapshot = metrics.snapshot(workspace_id="w", session_id="s")
    assert snapshot["estimated_tokens_saved"] < 0
    assert snapshot["optimization_percentage"] < 0
    assert snapshot["net_estimated_tokens_change"] > 0
    assert snapshot["tool_output_tokens_saved"] < 0
    assert snapshot["tool_output_tokens_added"] > 0


def test_duplicate_tool_output_is_replaced_but_keeps_protocol_response():
    seen = {}
    result = {"path": "a.py", "content": "1| " + "repeated code line " * 100}
    first, _ = compact_tool_output("read_file", result, seen_hashes=seen)
    second, reduced = compact_tool_output("read_file", result, seen_hashes=seen)
    assert first == result
    assert second["duplicate_of"] == "read_file"
    assert reduced["duplicate_tokens"] > 0


@pytest.mark.asyncio
async def test_context_agentloop_gateway_mockprovider_metrics_pipeline(tmp_path):
    file_path = tmp_path / "auth.py"
    file_path.write_text("def validate_token(token):\n    return token == 'ok'\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    index.refresh(workspace_id)  # indexing is explicit/background-owned, not chat-triggered
    metrics = OptimizationMetrics()
    provider = MockProvider(scripted_responses=[
        {"tool_calls": [{"id": "read-1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"auth.py"}'}}]},
        {"tool_calls": [{"id": "read-2", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"auth.py"}'}}]},
        {"tool_calls": [{"id": "finish-1", "type": "function", "function": {"name": "finish", "arguments": '{"summary":"Verified token validation."}'}}]},
    ])
    gateway = ModelGateway(provider, settings=Settings(model_provider="groq", model_max_retries=0), catalog=get_model_catalog())
    gateway.optimization_metrics = metrics
    context_service = ContextService(workspace, index, metrics)
    context, files = context_service.build_context(workspace_id, query="validate_token", session_id="task-a")
    assert "validate_token" in context
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace), code_index=index)
    system = {"role": "system", "content": "Keep safety rules."}
    result = await loop.run(
        task_id="task-a", workspace_id=workspace_id, task="Explain token validation", context=context,
        progress=[], is_cancelled=lambda: False, initial_messages=[system, dict(system)], allow_edits=False,
    )
    assert result.summary == "Verified token validation."
    assert len(provider.calls) == 3
    assert all(sum(message["role"] == "system" for message in call.messages) == 1 for call in provider.calls)
    assert "Explain token validation" in str(provider.calls[0].messages)
    assert any(m.get("tool_call_id") == "read-1" for m in provider.calls[1].messages)
    assert any(m.get("tool_calls", [{}])[0].get("id") == "read-1" for m in provider.calls[1].messages)
    duplicate_tool_message = next(m for m in provider.calls[2].messages if m.get("tool_call_id") == "read-2")
    assert "duplicate_of" in duplicate_tool_message["content"]
    snapshot = metrics.snapshot(workspace_id=workspace_id, session_id="task-a")
    assert snapshot["model_requests"] == 3
    assert snapshot["estimated_input_after"] > 0
    assert snapshot["estimated_tokens_saved"] > 0
    assert snapshot["duplicate_context_tokens_removed"] > 0
    assert metrics.snapshot(workspace_id="another", session_id="task-a")["model_requests"] == 0
    assert files == ["auth.py"]


@pytest.mark.asyncio
async def test_gateway_proactively_compacts_old_complete_tool_rounds():
    catalog = copy.deepcopy(get_model_catalog())
    catalog.profiles["sonnet"].context_capacity = 3_000
    catalog.profiles["sonnet"].max_output_tokens = 100
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=Settings(model_provider="groq", model_max_retries=0), catalog=catalog)
    metrics = OptimizationMetrics()
    gateway.optimization_metrics = metrics
    messages = [{"role": "system", "content": "Keep system rules."}]
    for number in range(8):
        messages.extend([
            {"role": "user", "content": f"Original requirement {number}."},
            {"role": "assistant", "content": "", "tool_calls": [{"id": f"call-{number}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"call-{number}", "content": json.dumps({"path": f"file-{number}.py", "content": "code " * 300})},
        ])
    messages.append({"role": "user", "content": "Latest requirement: retain this acceptance test."})
    response = await gateway.complete(messages, profile="sonnet", allow_fallback=False)
    optimized = provider.calls[0].messages
    assert response.content
    assert len(str(optimized)) < len(str(messages))
    assert optimized[0]["content"] == "Keep system rules."
    assert optimized[-1]["content"] == "Latest requirement: retain this acceptance test."
    call_ids = {call["id"] for message in optimized for call in message.get("tool_calls", [])}
    result_ids = {message["tool_call_id"] for message in optimized if message.get("role") == "tool"}
    assert call_ids == result_ids
    assert metrics.snapshot(workspace_id=None, session_id=None)["estimated_tokens_saved"] > 0


@pytest.mark.asyncio
async def test_gateway_uses_task_aware_soft_budget_before_hard_capacity():
    catalog = copy.deepcopy(get_model_catalog())
    catalog.profiles["sonnet"].context_capacity = 100_000
    catalog.profiles["sonnet"].max_output_tokens = 2_000
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=Settings(model_provider="groq", model_max_retries=0), catalog=catalog)
    metrics = OptimizationMetrics()
    gateway.optimization_metrics = metrics
    messages = [{"role": "system", "content": "Keep the policy unchanged."}, {"role": "user", "content": "Original task: debug auth.py."}]
    for number in range(12):
        messages.extend([
            {"role": "assistant", "content": "", "tool_calls": [{"id": f"long-{number}", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "src/auth.py"})}}]},
            {"role": "tool", "tool_call_id": f"long-{number}", "content": json.dumps({"path": "src/auth.py", "content": f"diagnostic line {number}: token test evidence " + "source " * 3_000})},
        ])
    messages.append({"role": "user", "content": "Latest correction: retain the new regression test."})
    full_size = estimate_tokens(messages)
    assert full_size < 100_000 - 2_000 - 1_000  # soft target, not model hard limit, activates
    await gateway.complete(messages, profile="sonnet", limits={"task": "Debug failing auth.py tests"}, allow_fallback=False)
    compacted = provider.calls[0].messages
    snapshot = metrics.snapshot(workspace_id=None, session_id=None)
    assert estimate_tokens(compacted) < full_size
    assert "Original task: debug auth.py." in str(compacted)
    assert "Latest correction: retain the new regression test." in str(compacted)
    assert snapshot["conversation_compaction_attempts"] == 1
    assert snapshot["conversation_compaction_activations"] == 1
    assert snapshot["context_budget_long_running"] == 1


def test_task_context_budgets_are_adaptive_and_do_not_exceed_hard_limit():
    from backend.services.conversation_context import preferred_input_budget
    messages = [{"role": "user", "content": "task"}]
    greeting, greeting_kind = preferred_input_budget(200_000, "hello", messages)
    selected, selected_kind = preferred_input_budget(200_000, "Explain the selected code", messages)
    repository, repository_kind = preferred_input_budget(200_000, "Analyze the whole repository", messages)
    assert (greeting, greeting_kind) == (4_000, "greeting")
    assert (selected, selected_kind) == (16_000, "selected_code")
    assert (repository, repository_kind) == (48_000, "repository_analysis")
    assert preferred_input_budget(10_000, "Debug the repo", messages)[0] < 10_000
    assert preferred_input_budget(200_000, "hello", messages, budget_overrides={"greeting": 2_500})[0] == 2_500


def test_compaction_is_progressive_and_never_splits_completed_tool_rounds():
    messages = [{"role": "system", "content": "Safety rules."}, {"role": "user", "content": "Original task: preserve token validation."}]
    for number in range(10):
        messages.extend([
            {"role": "assistant", "content": "", "tool_calls": [{"id": f"round-{number}", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": f"src/file{number}.py"})}}]},
            {"role": "tool", "tool_call_id": f"round-{number}", "content": json.dumps({"path": f"src/file{number}.py", "diagnostics": f"ERROR evidence {number}", "content": f"line evidence {number} ROUND-{number}-bulk " + "source " * 400})},
        ])
    messages.append({"role": "user", "content": "Latest instruction: keep the approval gate."})
    compacted = compact_conversation(messages, budget=5_000)
    ids = {call["id"] for item in compacted for call in item.get("tool_calls", [])}
    result_ids = {item["tool_call_id"] for item in compacted if item.get("role") == "tool"}
    text = json.dumps(compacted)
    assert ids == result_ids
    assert "Original task: preserve token validation." in text
    assert "Latest instruction: keep the approval gate." in text
    assert "ERROR evidence 6" in text  # old diagnostics survive in summaries
    assert "src/file0.py" in text
    assert text.count("ROUND-0-bulk") < 10


@pytest.mark.asyncio
async def test_anthropic_cache_control_metadata_and_usage_are_normalized(monkeypatch):
    captured = {}

    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"model": "m", "content": [{"type": "text", "text": "ok"}], "usage": {
                "input_tokens": 10, "output_tokens": 3,
                "cache_creation_input_tokens": 6, "cache_read_input_tokens": 4,
            }}

    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def post(self, url, *, headers, json):
            captured.update(body=json, headers=headers)
            return Response()

    monkeypatch.setattr("backend.providers.anthropic_provider.httpx.AsyncClient", Client)
    provider = AnthropicProvider("mock-key", base_url="http://mock.invalid")
    response = await provider.complete(ProviderRequest(
        model_id="m", messages=[{"role": "system", "content": "rules"}, {"role": "user", "content": "question"}],
        metadata={"enable_prompt_caching": True},
    ))
    assert captured["body"]["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert response.usage == TokenUsage(prompt_tokens=10, completion_tokens=3, total_tokens=13,
                                       cache_creation_input_tokens=6, cache_read_input_tokens=4)


def test_cache_token_cost_uses_configured_disjoint_rates_only():
    profile = ModelProfile(name="test", model_id="test", purpose="test", input_price_per_mtok=Decimal("1"),
                           output_price_per_mtok=Decimal("2"), cache_creation_price_per_mtok=Decimal("3"),
                           cache_read_price_per_mtok=Decimal("0.5"))
    actual = SpendingManager.estimate_actual_cost(profile, TokenUsage(
        prompt_tokens=10, completion_tokens=2, cache_creation_input_tokens=6, cache_read_input_tokens=4,
    ))
    assert actual == Decimal("0.000034")


def test_ranked_multi_term_retrieval_prefers_symbol_and_path_matches(tmp_path):
    (tmp_path / "auth_tokens.py").write_text("def validate_access_token(token):\n    return token is not None\n", encoding="utf-8")
    (tmp_path / "unrelated.py").write_text("def render_footer():\n    return 'token'\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    index.refresh(workspace_id)
    results = index.search(workspace_id, "validate token", limit=10)
    assert results
    assert results[0].path == "auth_tokens.py"
    symbols = index.symbols(workspace_id, "validate_access_token")
    assert symbols[0]["name"] == "validate_access_token"


def test_context_chunk_retrieval_reports_absolute_relevant_line_ranges(tmp_path):
    lines = [f"# ordinary {number}" for number in range(1, 181)]
    lines[149] = "def validate_access_token(token):"
    (tmp_path / "auth.py").write_text("\n".join(lines), encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    index.refresh(workspace_id)
    chunks = index.context_chunks(workspace_id, "validate_access_token", limit=2)
    assert chunks
    assert chunks[0]["line_start"] <= 150 <= chunks[0]["line_end"]
    assert "validate_access_token" in chunks[0]["content"]


def test_chat_context_retrieval_does_not_trigger_repository_index_refresh(tmp_path, monkeypatch):
    (tmp_path / "auth.py").write_text("def validate_token(): return True\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    monkeypatch.setattr(index, "refresh", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("chat requested sync index")))
    context, _ = ContextService(workspace, index).build_context(workspace_id, query="validate_token")
    assert context == ""
    assert index.status(workspace_id)["status"] == "not_indexed"


@pytest.mark.parametrize("query", ["Say hello in one short sentence", "Explain a Python list comprehension", "How does a JavaScript promise work?"])
def test_greetings_and_general_programming_questions_skip_workspace_retrieval(tmp_path, monkeypatch, query):
    (tmp_path / "main.py").write_text("def helper(): return 1\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    monkeypatch.setattr(index, "context_chunks", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unneeded retrieval")))
    context, _ = ContextService(workspace, index).build_context(workspace_id, query=query)
    assert context == ""


def test_ranked_search_uses_relevant_symbols_without_scanning_global_symbol_table(tmp_path, monkeypatch):
    (tmp_path / "auth.py").write_text("def validate_access_token(token): return True\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    index.refresh(workspace_id)
    monkeypatch.setattr(index, "symbols", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("global symbol scan")))
    found = index.search(workspace_id, "validate_access_token", limit=5)
    assert found and found[0].path == "auth.py"


def test_unrelated_login_form_query_does_not_retrieve_token_helpers(tmp_path):
    (tmp_path / "auth.py").write_text("\n".join(f"def helper_{i}(token): return token is not None" for i in range(100)), encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    index.refresh(workspace_id)
    query = "Find why the login form does not submit. TypeScript error: property onSubmit missing from LoginFormProps."
    context, _ = ContextService(workspace, index).build_context(workspace_id, query=query)
    assert context == ""


def test_context_allocator_prioritizes_selected_code_and_records_truncation(tmp_path, monkeypatch):
    source = tmp_path / "main.py"
    source.write_text("def main():\n    return 1\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    metrics = OptimizationMetrics()
    service = ContextService(workspace, optimization_metrics=metrics)
    monkeypatch.setenv("MANTIS_CONTEXT_MAX_CHARS", "90")
    context, _ = service.build_context(
        workspace_id, selection="SELECTED: preserve this code", terminal_output="T" * 200,
        context_refs=["@terminal", "@workspace"], query="main", session_id="session-a",
    )
    assert context.startswith("SELECTION:")
    assert service.diagnostics(workspace_id)["truncated"] is True
    assert metrics.snapshot(workspace_id=workspace_id, session_id="session-a")["truncated_tokens"] > 0


def test_run_command_compression_keeps_exit_code_and_diagnostics():
    output = {"command": ["pytest"], "exit_code": 1, "stderr": "\n".join([*("noise" for _ in range(250)), "FAILED tests/test_auth.py::test_token"]), "stdout": ""}
    compacted, reductions = compact_tool_output("run_command", output, max_chars=1000)
    assert compacted["exit_code"] == 1
    assert "FAILED tests/test_auth.py::test_token" in compacted["stderr"]
    assert reductions["truncated_tokens"] > 0
