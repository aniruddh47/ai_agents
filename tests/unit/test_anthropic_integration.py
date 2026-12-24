from __future__ import annotations

import json

import pytest

from backend.core.config import Settings, get_model_catalog
from backend.core.exceptions import ProviderError
from backend.core.schemas import ProviderRequest, TokenUsage
from backend.providers.anthropic_provider import AnthropicProvider
from backend.providers.mock_provider import MockProvider
from backend.providers.groq_provider import GroqProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.model_router import TaskComplexityRouter
from backend.services.spending_manager import SpendingBlocked, SpendingManager


def test_anthropic_messages_and_tools_are_native_shape():
    system, messages = AnthropicProvider._messages(
        [
            {"role": "system", "content": "Use the project conventions."},
            {"role": "user", "content": "Inspect login."},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "function": {"name": "read_file", "arguments": '{"path":"auth.py"}'}}]},
            {"role": "tool", "tool_call_id": "t1", "content": "def login(): ..."},
        ],
        {"enable_prompt_caching": True},
    )
    assert system[-1]["cache_control"] == {"type": "ephemeral"}
    assert messages[1]["content"][0]["type"] == "tool_use"
    assert messages[2]["content"][0]["type"] == "tool_result"
    tools = AnthropicProvider._tools([{"type": "function", "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}, "strict": True}}])
    assert tools == [{"name": "read_file", "description": "Read", "input_schema": {"type": "object"}, "strict": True}]


def test_anthropic_response_normalization_preserves_tool_and_cache_usage():
    response = AnthropicProvider._normalize_response(
        {"model": "claude-sonnet-5-5", "content": [{"type": "text", "text": "I found it."}, {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "auth.py"}}], "usage": {"input_tokens": 12, "output_tokens": 7, "cache_read_input_tokens": 5}},
        "claude-sonnet-5-5",
    )
    assert response.content == "I found it."
    assert response.tool_calls[0]["function"]["name"] == "read_file"
    assert json.loads(response.tool_calls[0]["function"]["arguments"]) == {"path": "auth.py"}
    assert response.usage == TokenUsage(prompt_tokens=12, completion_tokens=7, total_tokens=19, cache_read_input_tokens=5)


def test_anthropic_rate_limit_headers_are_normalized_without_auth_headers():
    import httpx

    metadata = AnthropicProvider._rate_limit_metadata(httpx.Headers({
        "anthropic-ratelimit-requests-remaining": "12",
        "anthropic-ratelimit-requests-reset": "2026-12-23T12:00:00Z",
        "retry-after": "3",
        "x-api-key": "must-not-be-recorded",
    }))
    assert metadata["rate_limits"]["anthropic-ratelimit-requests-remaining"] == "12"
    assert metadata["rate_limits"]["retry-after"] == "3"
    assert "x-api-key" not in metadata["rate_limits"]


def test_groq_rate_limit_headers_are_normalized_without_auth_headers():
    class Response:
        headers = {
            "x-ratelimit-remaining-requests": "99",
            "x-ratelimit-limit-tokens": "18000",
            "x-ratelimit-reset-tokens": "7.66s",
            "Authorization": "Bearer secret",
        }

    metadata = GroqProvider._rate_limit_metadata(Response())
    assert metadata["rate_limits"]["x-ratelimit-remaining-requests"] == "99"
    assert metadata["rate_limits"]["x-ratelimit-reset-tokens"] == "7.66s"
    assert "authorization" not in metadata["rate_limits"]


def test_anthropic_live_gateway_is_blocked_before_provider_call(tmp_path):
    settings = Settings(
        anthropic_live_calls_enabled=False,
        anthropic_api_key="synthetic-key",
        anthropic_max_request_cost_usd=0,
        anthropic_max_session_cost_usd=0,
        anthropic_max_daily_cost_usd=0,
        anthropic_max_total_cost_usd=0,
    )
    provider = AnthropicProvider("synthetic-key")
    gateway = ModelGateway(provider, settings=settings, catalog=get_model_catalog(), spending_manager=SpendingManager(settings, tmp_path / "spending.sqlite3"))
    with pytest.raises(ProviderError) as error:
        import asyncio
        asyncio.run(gateway.complete([{"role": "user", "content": "hello"}], profile="sonnet", allow_fallback=False))
    assert error.value.code == "live_calls_disabled"


def test_router_and_catalog_are_claude_only():
    catalog = get_model_catalog()
    assert set(catalog.profiles) == {"haiku", "sonnet", "opus"}
    router = TaskComplexityRouter()
    assert router.route("auto", "Explain what this function does.").selected == "haiku"
    assert router.route("auto", "Refactor the authentication service across 10 files", context_metadata={"affected_files": 10}).selected == "sonnet"
    assert router.route("opus", "deep reasoning").selected == "opus"
