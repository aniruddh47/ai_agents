from types import SimpleNamespace

import pytest

from backend.core.config import Settings, get_model_catalog
from backend.core.exceptions import ProviderError
from backend.main import create_app
from backend.core.schemas import ProviderRequest
from backend.providers.anthropic_provider import AnthropicProvider
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.context_service import ContextService
from backend.services.conversation_context import compact_conversation
from backend.services.usage_service import UsageService
from backend.services.code_index_service import CodeIndexService
from backend.services.workspace_service import WorkspaceService


def test_anthropic_cache_control_is_only_added_for_cacheable_prefixes():
    messages = [{"role": "system", "content": "stable"}, {"role": "user", "content": "x" * 3_000, "_cache_prefix": True}, {"role": "user", "content": "task"}]
    system, converted, tools = AnthropicProvider._request_parts(ProviderRequest(model_id="claude-haiku-5-5", messages=messages))
    assert "cache_control" not in system[0]
    assert converted[0]["content"][0]["cache_control"] == {"type": "ephemeral", "ttl": "5m"}
    assert "_cache_prefix" not in converted[0]
    assert tools is None


def test_anthropic_cache_prefix_respects_sonnet_minimum():
    _, converted, _ = AnthropicProvider._request_parts(ProviderRequest(model_id="claude-sonnet-5-5", messages=[{"role": "user", "content": "x" * 2_100, "_cache_prefix": True}]))
    assert converted[0]["content"][0]["cache_control"]["ttl"] == "5m"


def test_anthropic_caches_stable_tool_schema_at_supported_prefix_size():
    tools = [{"type": "function", "function": {"name": "lookup", "description": "x" * 5_000, "parameters": {"type": "object", "properties": {}}}}]
    _, _, converted = AnthropicProvider._request_parts(ProviderRequest(model_id="claude-sonnet-5-5", messages=[{"role": "user", "content": "task"}], tools=tools))
    assert converted[-1]["cache_control"] == {"type": "ephemeral", "ttl": "5m"}


def test_anthropic_provider_translates_openai_tool_history_and_results():
    source = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call-1", "function": {"name": "read_file", "arguments": "{\"path\":\"main.py\"}"}}]},
        {"role": "tool", "tool_call_id": "call-1", "content": "source"},
        {"role": "tool", "tool_call_id": "call-2", "content": "second result"},
    ]
    _, messages, _ = AnthropicProvider._request_parts(ProviderRequest(model_id="claude-sonnet-5-5", messages=source))
    assert messages[0]["content"][0]["type"] == "tool_use"
    assert messages[0]["content"][0]["input"] == {"path": "main.py"}
    assert messages[1]["role"] == "user"
    assert [item["tool_use_id"] for item in messages[1]["content"]] == ["call-1", "call-2"]


def test_anthropic_usage_maps_cache_token_fields():
    response = SimpleNamespace(model="claude-sonnet-5-5", content=[SimpleNamespace(type="text", text="ok")], usage=SimpleNamespace(input_tokens=10, output_tokens=4, cache_creation_input_tokens=100, cache_read_input_tokens=50))
    mapped = AnthropicProvider._map_response(response, "claude-sonnet-5-5")
    assert mapped.usage.prompt_tokens == 10
    assert mapped.usage.cache_creation_tokens == 100
    assert mapped.usage.cache_read_tokens == 50
    assert mapped.usage.total_tokens == 164


def test_anthropic_model_routing_selects_simple_and_complex_profiles():
    settings = Settings(model_provider="anthropic", anthropic_api_key="test")
    gateway = ModelGateway(settings=settings, catalog=get_model_catalog())
    assert gateway.route_profile("What does this error mean?", "auto") == "claude-simple"
    assert gateway.route_profile("Implement a multi-file architecture migration", "auto") == "claude-complex"
    assert gateway.select_profile("coding") == "claude-complex"


def test_usage_service_records_cost_cache_savings_and_budgets(tmp_path):
    service = UsageService(tmp_path / "usage.sqlite3", pricing={"claude-test": {"input": 1, "output": 5, "cache_write": 1.25, "cache_read": .1}}, daily_limit=5, monthly_limit=20)
    service.record("claude-test", input_tokens=100, output_tokens=20, cache_creation_tokens=1000, cache_read_tokens=1000)
    summary = service.summary()
    assert summary["today"]["api_calls"] == 1
    assert summary["today"]["input_tokens"] == 100
    assert summary["today"]["cache_creation_tokens"] == 1000
    assert summary["today"]["cache_read_tokens"] == 1000
    assert summary["today"]["cache_savings_usd"] > 0
    service.record("claude-test", input_tokens=0, output_tokens=0, api_call=False, cache_hit=True)
    assert service.summary()["today"]["cache_hits"] == 1
    service.update_budget(1.25, 9, 60)
    assert service.summary()["budget"]["daily_limit"] == 1.25


def test_usage_dashboard_api_reads_and_updates_budget(tmp_path):
    from fastapi.testclient import TestClient
    app = create_app(settings=Settings(), gateway=ModelGateway(MockProvider()), usage_db_path=tmp_path / "usage-api.sqlite3")
    with TestClient(app, headers={"X-Development-Token": app.state.session_token}) as client:
        summary = client.get("/api/v1/usage")
        assert summary.status_code == 200
        assert "today" in summary.json()
        updated = client.put("/api/v1/usage/budget", json={"daily_limit": 3, "monthly_limit": 30, "warning_percent": 75})
        assert updated.status_code == 200
        assert updated.json()["daily_limit"] == 3


def test_context_selection_includes_relevant_indexed_snippet_only(tmp_path):
    (tmp_path / "auth.py").write_text("def check_token(token):\n    return token == 'ok'\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("def unrelated_math():\n    return 10 + 20\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    index.refresh(workspace_id)
    context, files = ContextService(workspace, code_index=index).build_context(workspace_id, query="validate token authentication")
    assert "check_token" in context
    assert "other.py" not in files
    assert "auth.py" in files


def test_conversation_compaction_preserves_requirements_and_recent_context():
    messages = [{"role": "user", "content": "Requirement: Keep the public API stable and fix parser.py."}, {"role": "assistant", "content": "Decision: parser.py stays backward compatible."}]
    messages.extend({"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(16))
    compacted = compact_conversation(messages, recent_count=6)
    assert compacted[0]["role"] == "system"
    assert "public API stable" in compacted[0]["content"]
    assert compacted[-1]["content"] == "turn 15"


@pytest.mark.asyncio
async def test_safe_response_cache_does_not_reuse_context_questions():
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=get_model_catalog())
    await gateway.complete([{"role": "user", "content": "Define recursion"}])
    await gateway.complete([{"role": "user", "content": "Define recursion"}])
    assert len(provider.calls) == 1
    await gateway.complete([{"role": "system", "content": "project context"}, {"role": "user", "content": "What does this file do?"}])
    assert len(provider.calls) == 2


@pytest.mark.asyncio
async def test_spending_limit_blocks_before_anthropic_provider_call(tmp_path):
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=Settings(model_provider="anthropic", anthropic_daily_limit_usd=0.00001), catalog=get_model_catalog())
    gateway.usage_service = UsageService(tmp_path / "usage.sqlite3", pricing={"claude-haiku-5-5": {"input": .1, "output": .5, "cache_write": .125, "cache_read": .01}}, daily_limit=0.00001)
    with pytest.raises(ProviderError, match="spending limit"):
        await gateway.complete([{"role": "user", "content": "Explain this substantial input"}], profile="claude-simple")
    assert not provider.calls
