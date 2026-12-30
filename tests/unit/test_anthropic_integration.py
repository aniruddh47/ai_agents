from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.core.config import ModelCatalog, ModelProfile, ProviderCatalog, ProviderConfig, Settings, get_model_catalog
from backend.core.exceptions import ProviderError
from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.providers.anthropic_provider import AnthropicProvider
from backend.providers.base_provider import BaseProvider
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


def test_anthropic_groups_all_tool_results_in_the_immediate_next_message():
    _, messages = AnthropicProvider._messages(
        [
            {"role": "user", "content": "Inspect both files."},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "one", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": "two", "function": {"name": "read_file", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "one", "content": "first"},
            {"role": "tool", "tool_call_id": "two", "content": "second"},
        ],
        {},
    )
    assert messages[1]["content"][0]["type"] == "tool_use"
    assert messages[2]["role"] == "user"
    assert [block["tool_use_id"] for block in messages[2]["content"]] == ["one", "two"]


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


@pytest.mark.asyncio
async def test_anthropic_400_logs_complete_redacted_body(monkeypatch, caplog):
    import httpx

    request = httpx.Request("POST", "http://mock.invalid/v1/messages")
    response = httpx.Response(
        400,
        request=request,
        text='{"type":"error","error":{"type":"invalid_request_error","message":"max_tokens is too large"},"token":"sk-test-secret-value"}',
    )

    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, *, headers, json):
            raise httpx.HTTPStatusError("400 Bad Request", request=request, response=response)

    monkeypatch.setattr("backend.providers.anthropic_provider.httpx.AsyncClient", Client)
    caplog.set_level("ERROR", logger="backend.providers.anthropic_provider")

    with pytest.raises(ProviderError) as error:
        await AnthropicProvider("mock-key", base_url="http://mock.invalid").complete(
            ProviderRequest(model_id="m", messages=[{"role": "user", "content": "question"}])
        )

    assert "max_tokens is too large" in caplog.text
    assert "sk-test-secret-value" not in caplog.text
    assert "[redacted]" in caplog.text
    assert "max_tokens is too large" in str(error.value)


@pytest.mark.asyncio
async def test_anthropic_usage_limit_400_fixture_classifies_as_usage_limit(monkeypatch):
    import httpx

    fixture_body = (Path(__file__).parents[1] / "fixtures" / "anthropic_usage_limit_400.json").read_text(encoding="utf-8")
    request = httpx.Request("POST", "http://mock.invalid/v1/messages")
    response = httpx.Response(400, request=request, text=fixture_body)

    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, *, headers, json):
            raise httpx.HTTPStatusError("400 Bad Request", request=request, response=response)

    monkeypatch.setattr("backend.providers.anthropic_provider.httpx.AsyncClient", Client)

    with pytest.raises(ProviderError) as error:
        await AnthropicProvider("mock-key", base_url="http://mock.invalid").complete(
            ProviderRequest(model_id="claude-sonnet-5-5", messages=[{"role": "user", "content": "question"}])
        )

    assert error.value.category == "usage_limit"
    assert error.value.code == "usage_limit"
    assert "specified workspace API usage limits" in str(error.value)


@pytest.mark.asyncio
async def test_ask_auto_usage_limit_reaches_approved_groq(monkeypatch, tmp_path):
    fixture_body = (Path(__file__).parents[1] / "fixtures" / "anthropic_usage_limit_400.json").read_text(encoding="utf-8")
    anthropic_model = "claude-sonnet-5-5"
    groq_model = "openai/gpt-oss-20b"
    catalog = ModelCatalog(
        approved_models=[anthropic_model, groq_model],
        profiles={
            "sonnet": ModelProfile(name="sonnet", model_id=anthropic_model, provider="anthropic", purpose="primary"),
            "groq_fallback": ModelProfile(name="groq_fallback", model_id=groq_model, provider="groq", purpose="approved fallback"),
        },
    )
    providers = ProviderCatalog(providers=[
        ProviderConfig(name="anthropic", api_key_env="ANTHROPIC_API_KEY", models=[anthropic_model], supports_tools=True, approved_for_repo_code=True, priority=10),
        ProviderConfig(name="groq", api_key_env="GROQ_API_KEY", models=[groq_model], supports_tools=True, approved_for_repo_code=True, priority=100),
    ])

    class FixtureProvider(BaseProvider):
        def __init__(self, name: str):
            self.name = name
            self.is_live = False
            self.calls: list[ProviderRequest] = []

        async def complete(self, request: ProviderRequest) -> ProviderResponse:
            self.calls.append(request)
            if self.name == "anthropic":
                raise ProviderError(fixture_body, code="bad_request", category="bad_request", status_code=400, body=fixture_body)
            return ProviderResponse(content="Groq fallback answer", model=request.model_id, provider_metadata={"provider": "groq"})

    anthropic = FixtureProvider("anthropic")
    groq = FixtureProvider("groq")
    gateway = ModelGateway(
        anthropic,
        settings=Settings(model_max_retries=0),
        catalog=catalog,
        provider_catalog=providers,
    )
    monkeypatch.setattr(gateway, "_provider_for_profile", lambda profile: groq if profile.provider == "groq" else anthropic)

    response = await gateway.complete([{"role": "user", "content": "short question"}], profile="sonnet", allow_fallback=True)

    assert [call.model_id for call in anthropic.calls] == [anthropic_model]
    assert [call.model_id for call in groq.calls] == [groq_model]
    assert response.model_used == groq_model
    assert response.provider_metadata["fallback_reason"] == "usage_limit"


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


def test_router_and_catalog_keep_claude_coding_and_groq_general():
    catalog = get_model_catalog()
    assert set(catalog.profiles) == {"haiku", "sonnet", "opus", "groq"}
    assert catalog.alias("groq").provider == "groq"
    assert catalog.alias("sonnet").provider == "anthropic"
    router = TaskComplexityRouter()
    assert router.route("auto", "Explain what this function does.").selected == "haiku"
    assert router.route("auto", "Refactor the authentication service across 10 files", context_metadata={"affected_files": 10}).selected == "sonnet"
    assert router.route("opus", "deep reasoning").selected == "opus"
