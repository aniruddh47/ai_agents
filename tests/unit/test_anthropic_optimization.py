from types import SimpleNamespace

import pytest

from backend.core.config import Settings, get_model_catalog
from backend.core.exceptions import ConfigurationError, ProviderError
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
from backend.services.optimization_service import OptimizationService
from backend.services.cache_diagnostics import process_cache_diagnostic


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


def test_anthropic_response_maps_message_id_and_diagnostic_token_estimate():
    reason = SimpleNamespace(type="system_changed", cache_missed_input_tokens=321)
    response = SimpleNamespace(id="msg_123", model="claude-sonnet-5-5", diagnostics=SimpleNamespace(cache_miss_reason=reason), content=[], usage=SimpleNamespace(input_tokens=10, output_tokens=4))
    mapped = AnthropicProvider._map_response(response, "claude-sonnet-5-5")
    assert mapped.message_id == "msg_123"
    assert mapped.diagnostics == {"cache_miss_reason": {"type": "system_changed", "cache_missed_input_tokens": 321}}
    missing_field = SimpleNamespace(model="claude", content=[], usage=SimpleNamespace(input_tokens=0, output_tokens=0))
    assert AnthropicProvider._map_response(missing_field, "claude").diagnostics is None


@pytest.mark.parametrize("reason", ["model_changed", "system_changed", "tools_changed", "messages_changed", "previous_message_not_found", "unavailable"])
def test_cache_diagnostic_processor_explains_all_official_categories(reason):
    result = process_cache_diagnostic({"cache_miss_reason": {"type": reason, "cache_missed_input_tokens": 7}}, previous_message_id="msg_prev")
    assert result["status"] == "reason_reported"
    assert result["miss_reason"] == reason
    assert result["explanation"] and result["suggested_investigation"]
    assert result["cache_missed_input_tokens"] == 7


def test_cache_diagnostic_processor_does_not_infer_from_missing_result():
    assert process_cache_diagnostic(None, previous_message_id="msg_prev")["status"] == "unavailable"
    assert process_cache_diagnostic({}, previous_message_id="msg_prev")["status"] == "no_divergence"
    assert process_cache_diagnostic({"cache_miss_reason": None}, previous_message_id="msg_prev")["status"] == "pending"
    assert process_cache_diagnostic({}, previous_message_id=None)["status"] == "first_request"


def test_anthropic_diagnostics_normalization_distinguishes_null_pending_and_absent():
    explicit_null = AnthropicProvider._response_diagnostics(SimpleNamespace(diagnostics=None, model_fields_set={"diagnostics"}))
    pending = AnthropicProvider._diagnostics_data(SimpleNamespace(cache_miss_reason=None))
    unavailable = AnthropicProvider._response_diagnostics(SimpleNamespace(diagnostics=None, model_fields_set=set()))
    assert process_cache_diagnostic(explicit_null, previous_message_id="msg_prev")["status"] == "no_divergence"
    assert process_cache_diagnostic(pending, previous_message_id="msg_prev")["status"] == "pending"
    assert process_cache_diagnostic(unavailable, previous_message_id="msg_prev")["status"] == "unavailable"


def test_diagnostic_response_ids_are_isolated_by_conversation_user_and_workspace(tmp_path):
    service = OptimizationService(db_path=tmp_path / "diagnostics.sqlite3")
    usage = SimpleNamespace(prompt_tokens=3, completion_tokens=2, cache_creation_tokens=0, cache_read_tokens=0)
    service.record_claude_diagnostics(user_key="u1", workspace_id="w1", conversation_id="c1", model="claude", response_id="msg_1", previous_response_id=None, diagnostics=None, usage=usage)
    assert service.previous_claude_response_id(user_key="u1", workspace_id="w1", conversation_id="c1") == "msg_1"
    for user, workspace, conversation in (("u1", "w1", "c2"), ("u2", "w1", "c1"), ("u1", "w2", "c1")):
        assert service.previous_claude_response_id(user_key=user, workspace_id=workspace, conversation_id=conversation) is None
    result = service.claude_diagnostics_summary()
    assert result["total_diagnostic_requests"] == 1
    assert result["recent"][0]["response_id"] == "msg_1"


def test_anthropic_model_routing_selects_simple_and_complex_profiles():
    settings = Settings(model_provider="anthropic", anthropic_api_key="test")
    gateway = ModelGateway(settings=settings, catalog=get_model_catalog())
    assert gateway.route_profile("What does this error mean?", "auto") == "claude-simple"
    assert gateway.route_profile("Implement a multi-file architecture migration", "auto") == "claude-complex"
    assert gateway.select_profile("coding") == "claude-complex"
    assert gateway.route_profile("Explain this", "general") == "claude-simple"
    with pytest.raises(ConfigurationError):
        gateway.route_profile("Explain this", "unconfigured-model-profile")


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
        diagnostics = client.get("/api/v1/usage/cache-diagnostics")
        assert diagnostics.status_code == 200
        assert diagnostics.json()["total_diagnostic_requests"] == 0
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
    assert compacted[0]["role"] == "user"
    assert "public API stable" in compacted[0]["content"]
    assert compacted[-1]["content"] == "turn 15"


def test_conversation_compaction_preserves_original_system_and_whole_recent_request():
    system = "Follow these exact system instructions. Do not discard them."
    request = "Keep api.py and preserve this constraint: " + ("important details " * 500)
    messages = [{"role": "system", "content": system}]
    messages.extend({"role": "user" if index % 2 == 0 else "assistant", "content": f"turn-{index}"} for index in range(20))
    messages.append({"role": "user", "content": request})
    compacted = compact_conversation(messages, recent_count=4, summary_limit=500, recent_limit=8_000)
    assert compacted[0] == {"role": "system", "content": system}
    assert compacted[-1] == {"role": "user", "content": request}


@pytest.mark.asyncio
async def test_safe_response_cache_does_not_reuse_context_questions():
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=get_model_catalog())
    await gateway.complete([{"role": "user", "content": "Define recursion"}], optimization_context={"user_key": "alice"})
    await gateway.complete([{"role": "user", "content": "Define recursion"}], optimization_context={"user_key": "alice"})
    assert len(provider.calls) == 1
    await gateway.complete([{"role": "system", "content": "project context"}, {"role": "user", "content": "What does this file do?"}], optimization_context={"user_key": "alice"})
    assert len(provider.calls) == 2
    await gateway.complete([{"role": "user", "content": "Define recursion"}])
    assert len(provider.calls) == 3


def test_unoptimized_response_cache_key_requires_user_and_varies_by_generation_config():
    messages = [{"role": "user", "content": "Define recursion"}]
    assert ModelGateway._safe_response_key(messages, "general", "model-a") is None
    base = ModelGateway._safe_response_key(messages, "general", "model-a", user_key="alice", max_tokens=512)
    assert base
    assert base != ModelGateway._safe_response_key(messages, "general", "model-a", user_key="alice", max_tokens=1024)
    assert OptimizationService.scope_cache_key(base, workspace_id="", user_key="alice") != OptimizationService.scope_cache_key(
        base, workspace_id="", user_key="bob",
    )


@pytest.mark.asyncio
async def test_spending_limit_blocks_before_anthropic_provider_call(tmp_path):
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=Settings(model_provider="anthropic", anthropic_daily_limit_usd=0.00001), catalog=get_model_catalog())
    gateway.usage_service = UsageService(tmp_path / "usage.sqlite3", pricing={"claude-haiku-5-5": {"input": .1, "output": .5, "cache_write": .125, "cache_read": .01}}, daily_limit=0.00001)
    with pytest.raises(ProviderError, match="spending limit"):
        await gateway.complete([{"role": "user", "content": "Explain this substantial input"}], profile="claude-simple")
    assert not provider.calls


@pytest.mark.asyncio
async def test_gateway_threads_diagnostic_response_id_through_consecutive_turns(tmp_path):
    from backend.core.schemas import ProviderResponse

    requests = []
    responses = [
        SimpleNamespace(id="msg_first", model="claude-haiku-5-5", diagnostics=None,
                        content=[SimpleNamespace(type="text", text="first")],
                        usage=SimpleNamespace(input_tokens=5, output_tokens=2, cache_creation_input_tokens=0, cache_read_input_tokens=0)),
        SimpleNamespace(id="msg_second", model="claude-haiku-5-5", diagnostics=SimpleNamespace(cache_miss_reason=SimpleNamespace(type="system_changed", cache_missed_input_tokens=2)),
                        content=[SimpleNamespace(type="text", text="second")],
                        usage=SimpleNamespace(input_tokens=6, output_tokens=3, cache_creation_input_tokens=0, cache_read_input_tokens=0)),
    ]

    class Endpoint:
        async def create(self, **kwargs):
            requests.append(kwargs)
            return responses.pop(0)

    endpoint = Endpoint()
    provider = AnthropicProvider("test-key")
    provider._client = SimpleNamespace(messages=endpoint, beta=SimpleNamespace(messages=endpoint))
    settings = Settings(model_provider="anthropic", anthropic_api_key="test-key", model_max_retries=0)
    gateway = ModelGateway(provider, settings=settings, catalog=get_model_catalog())
    gateway.optimization_service = OptimizationService(db_path=tmp_path / "optimization.sqlite3")
    common = {"conversation_id": "conv-1", "user_key": "user-1", "workspace_id": "workspace-1", "task": "explain"}
    await gateway.complete([{"role": "user", "content": "first"}], profile="claude-simple", optimization_context=common)
    await gateway.complete([{"role": "user", "content": "second"}], profile="claude-simple", optimization_context=common)
    assert requests[0]["diagnostics"] == {"previous_message_id": None}
    assert requests[1]["diagnostics"] == {"previous_message_id": "msg_first"}
    assert gateway.optimization_service.previous_claude_response_id(user_key="user-1", workspace_id="workspace-1", conversation_id="conv-1") == "msg_second"
    row = gateway.optimization_service.claude_diagnostics_summary()["recent"][0]
    assert row["miss_reason"] == "system_changed"
    assert row["cache_missed_input_tokens"] == 2


@pytest.mark.asyncio
async def test_diagnostic_storage_failure_does_not_fail_model_response(tmp_path, monkeypatch):
    from backend.core.schemas import ProviderResponse, TokenUsage
    calls = []

    class FakeAnthropic(AnthropicProvider):
        async def complete(self, request):
            calls.append(request)
            assert request.diagnostics_enabled
            return ProviderResponse(content="answer", model=request.model_id, message_id="msg_ok", usage=TokenUsage())

    gateway = ModelGateway(FakeAnthropic("test"), settings=Settings(model_provider="anthropic", model_max_retries=0), catalog=get_model_catalog())
    gateway.optimization_service = OptimizationService(db_path=tmp_path / "optimization.sqlite3")
    monkeypatch.setattr(gateway.optimization_service, "record_claude_diagnostics", lambda **kwargs: (_ for _ in ()).throw(OSError("db down")))
    monkeypatch.setattr(gateway.optimization_service, "record", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("db down")))
    response = await gateway.complete([{"role": "user", "content": "hello"}], profile="claude-simple", optimization_context={"conversation_id": "conv", "user_key": "user", "task": "hello"})
    assert response.content == "answer"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_streaming_diagnostics_are_saved_only_after_successful_completion(tmp_path):
    request_kwargs = []
    final = SimpleNamespace(id="msg_stream", model="claude-haiku-5-5",
                            diagnostics=SimpleNamespace(cache_miss_reason=SimpleNamespace(type="tools_changed", cache_missed_input_tokens=9)),
                            content=[], usage=SimpleNamespace(input_tokens=12, output_tokens=3, cache_creation_input_tokens=2, cache_read_input_tokens=4))

    class Stream:
        @property
        def text_stream(self):
            async def chunks():
                yield "hello"
                yield " world"
            return chunks()
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def get_final_message(self): return final

    class Endpoint:
        def stream(self, **kwargs):
            request_kwargs.append(kwargs)
            return Stream()

    endpoint = Endpoint()
    provider = AnthropicProvider("test-key")
    provider._client = SimpleNamespace(messages=endpoint, beta=SimpleNamespace(messages=endpoint))
    gateway = ModelGateway(provider, settings=Settings(model_provider="anthropic", model_max_retries=0), catalog=get_model_catalog())
    gateway.optimization_service = OptimizationService(db_path=tmp_path / "stream.sqlite3")
    gateway.optimization_service.record_claude_diagnostics(
        user_key="u", workspace_id="ws", conversation_id="stream-conv", model="claude-haiku-5-5",
        response_id="msg_previous", previous_response_id=None, diagnostics=None,
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, cache_creation_tokens=0, cache_read_tokens=0),
    )
    chunks = [chunk async for chunk in gateway.stream(
        [{"role": "user", "content": "stream"}], profile="claude-simple",
        optimization_context={"conversation_id": "stream-conv", "workspace_id": "ws", "user_key": "u"},
    )]
    assert chunks == ["hello", " world"]
    assert request_kwargs[0]["diagnostics"] == {"previous_message_id": "msg_previous"}
    assert gateway.optimization_service.previous_claude_response_id(user_key="u", workspace_id="ws", conversation_id="stream-conv") == "msg_stream"
    summary = gateway.optimization_service.claude_diagnostics_summary()
    assert summary["miss_reasons"] == {"tools_changed": 1}
    assert summary["cache_missed_input_tokens"] == 9


@pytest.mark.asyncio
async def test_anthropic_request_without_diagnostics_keeps_messages_endpoint_compatibility():
    calls = []
    response = SimpleNamespace(id="msg_compat", model="claude", diagnostics=None, content=[], usage=SimpleNamespace(input_tokens=1, output_tokens=1))

    class Endpoint:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return response

    plain = Endpoint()
    beta = Endpoint()
    provider = AnthropicProvider("test-key")
    provider._client = SimpleNamespace(messages=plain, beta=SimpleNamespace(messages=beta))
    await provider.complete(ProviderRequest(model_id="claude", messages=[{"role": "user", "content": "hello"}]))
    assert len(calls) == 1 and calls[0] == {"model": "claude", "max_tokens": 2048, "messages": [{"role": "user", "content": "hello"}], "timeout": 60.0}


@pytest.mark.asyncio
async def test_rate_limit_does_not_trigger_unsafe_plain_request_retry():
    class TooManyRequests(Exception):
        status_code = 429

    calls = []
    class Endpoint:
        async def create(self, **kwargs):
            calls.append(kwargs)
            raise TooManyRequests("429 rate limit")

    endpoint = Endpoint()
    provider = AnthropicProvider("test-key")
    provider._client = SimpleNamespace(messages=endpoint, beta=SimpleNamespace(messages=endpoint))
    with pytest.raises(Exception, match="rate limit"):
        await provider.complete(ProviderRequest(model_id="claude", messages=[{"role": "user", "content": "hello"}], diagnostics_enabled=True))
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_unsupported_diagnostics_falls_back_to_existing_messages_endpoint():
    class UnsupportedDiagnostics(Exception):
        status_code = 400

    beta_calls = []
    plain_calls = []
    response = SimpleNamespace(id="msg_fallback", model="claude", diagnostics=None, content=[], usage=SimpleNamespace(input_tokens=2, output_tokens=1))

    class BetaEndpoint:
        async def create(self, **kwargs):
            beta_calls.append(kwargs)
            raise UnsupportedDiagnostics("unknown diagnostics parameter")

    class PlainEndpoint:
        async def create(self, **kwargs):
            plain_calls.append(kwargs)
            return response

    provider = AnthropicProvider("test-key")
    provider._client = SimpleNamespace(messages=PlainEndpoint(), beta=SimpleNamespace(messages=BetaEndpoint()))
    mapped = await provider.complete(ProviderRequest(model_id="claude", messages=[{"role": "user", "content": "hello"}], diagnostics_enabled=True))
    assert beta_calls[0]["diagnostics"] == {"previous_message_id": None}
    assert "diagnostics" not in plain_calls[0]
    assert mapped.diagnostics == {"_unavailable": True}
    assert mapped.message_id == "msg_fallback"


@pytest.mark.asyncio
async def test_interrupted_anthropic_stream_does_not_save_response_id(tmp_path):
    class Stream:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        @property
        def text_stream(self):
            async def chunks():
                yield "partial"
                raise OSError("connection interrupted")
            return chunks()

    class Endpoint:
        def stream(self, **kwargs): return Stream()

    endpoint = Endpoint()
    provider = AnthropicProvider("test-key")
    provider._client = SimpleNamespace(messages=endpoint, beta=SimpleNamespace(messages=endpoint))
    gateway = ModelGateway(provider, settings=Settings(model_provider="anthropic", model_max_retries=0), catalog=get_model_catalog())
    gateway.optimization_service = OptimizationService(db_path=tmp_path / "interrupted.sqlite3")
    async def consume():
        async for _ in gateway.stream(
            [{"role": "user", "content": "stream"}], profile="claude-simple",
            optimization_context={"conversation_id": "conv", "user_key": "user", "workspace_id": "ws"},
        ):
            pass
    with pytest.raises(ProviderError, match="streaming request failed"):
        await consume()
    assert gateway.optimization_service.previous_claude_response_id(user_key="user", workspace_id="ws", conversation_id="conv") is None
