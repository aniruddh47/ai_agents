from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.core.config import ModelCatalog, ModelProfile, ProviderCatalog, ProviderConfig, Settings
from backend.core.exceptions import ProviderError
from backend.core.schemas import ProviderRequest
from backend.providers.groq_provider import GroqProvider
from backend.providers.model_gateway import ModelGateway


def _catalog() -> tuple[ModelCatalog, ProviderCatalog]:
    model_id = "openai/gpt-oss-20b"
    return (
        ModelCatalog(
            approved_models=[model_id],
            profiles={
                "groq": ModelProfile(
                    name="groq",
                    model_id=model_id,
                    provider="groq",
                    purpose="test",
                    max_output_tokens=4096,
                )
            },
        ),
        ProviderCatalog(
            providers=[
                ProviderConfig(
                    name="groq",
                    api_key_env="GROQ_API_KEY",
                    models=[model_id],
                    supports_tools=True,
                    approved_for_repo_code=True,
                )
            ]
        ),
    )


def _response(message: object, *, finish_reason: str = "stop") -> object:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)],
        usage=SimpleNamespace(prompt_tokens=11, completion_tokens=17, total_tokens=28),
    )


@pytest.mark.asyncio
async def test_groq_forwards_output_limit_and_preserves_usage(monkeypatch):
    captured: dict[str, object] = {}

    def completion(**kwargs):
        captured.update(kwargs)
        return _response(SimpleNamespace(content="complete answer", tool_calls=[]))

    monkeypatch.setitem(__import__("sys").modules, "litellm", SimpleNamespace(completion=completion))
    result = await GroqProvider("test-key").complete(
        ProviderRequest(model_id="openai/gpt-oss-20b", messages=[{"role": "user", "content": "x"}], max_tokens=4096)
    )

    assert captured["max_tokens"] == 4096
    assert result.content == "complete answer"
    assert result.usage.prompt_tokens == 11
    assert result.usage.completion_tokens == 17
    assert result.usage.total_tokens == 28


@pytest.mark.asyncio
async def test_groq_sends_one_openai_tool_result_per_tool_call(monkeypatch):
    captured: dict[str, object] = {}

    def completion(**kwargs):
        captured.update(kwargs)
        return _response(SimpleNamespace(content="done", tool_calls=[]))

    monkeypatch.setitem(__import__("sys").modules, "litellm", SimpleNamespace(completion=completion))
    await GroqProvider("test-key").complete(
        ProviderRequest(
            model_id="openai/gpt-oss-20b",
            messages=[
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "one", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                    {"id": "two", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                ]},
                {"role": "tool", "tool_call_id": "one", "content": "first"},
                {"role": "tool", "tool_call_id": "two", "content": "second"},
            ],
        )
    )
    messages = captured["messages"]
    assert [item["tool_call_id"] for item in messages[1:]] == ["one", "two"]


@pytest.mark.asyncio
async def test_groq_clamps_qwen_output_limit_to_provider_maximum(monkeypatch):
    captured: dict[str, object] = {}

    def completion(**kwargs):
        captured.update(kwargs)
        return _response(SimpleNamespace(content="complete answer", tool_calls=[]))

    monkeypatch.setitem(__import__("sys").modules, "litellm", SimpleNamespace(completion=completion))
    await GroqProvider("test-key").complete(
        ProviderRequest(model_id="qwen/qwen3.8-27b", messages=[{"role": "user", "content": "x"}], max_tokens=32_768)
    )

    assert captured["max_tokens"] == 16_384


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
async def test_gateway_rejects_reasoning_only_without_exposing_internal_reasoning(monkeypatch, field):
    message = SimpleNamespace(content=None, tool_calls=[])
    setattr(message, field, "A useful reasoning-only answer")
    monkeypatch.setitem(
        __import__("sys").modules,
        "litellm",
        SimpleNamespace(completion=lambda **_: _response(message)),
    )

    catalog, provider_catalog = _catalog()
    settings = Settings(
        model_provider="groq",
        development_agent_provider="groq",
        default_model_profile="groq",
        model_max_retries=0,
    )
    gateway = ModelGateway(
        GroqProvider("test-key"),
        settings=settings,
        catalog=catalog,
        provider_catalog=provider_catalog,
    )

    with pytest.raises(ProviderError) as error:
        await gateway.complete([{"role": "user", "content": "x"}], profile="groq", allow_fallback=False)

    assert error.value.category == "empty_response"
    assert "A useful reasoning-only answer" not in str(error.value)


@pytest.mark.asyncio
async def test_groq_prefers_visible_content_over_reasoning(monkeypatch):
    message = SimpleNamespace(content="final answer", reasoning="internal reasoning", tool_calls=[])
    monkeypatch.setitem(
        __import__("sys").modules,
        "litellm",
        SimpleNamespace(completion=lambda **_: _response(message)),
    )

    result = await GroqProvider("test-key").complete(
        ProviderRequest(model_id="openai/gpt-oss-20b", messages=[{"role": "user", "content": "x"}])
    )

    assert result.content == "final answer"


@pytest.mark.asyncio
async def test_gateway_rejects_missing_content_instead_of_returning_blank(monkeypatch):
    message = SimpleNamespace(tool_calls=[])
    monkeypatch.setitem(
        __import__("sys").modules,
        "litellm",
        SimpleNamespace(completion=lambda **_: _response(message)),
    )
    catalog, provider_catalog = _catalog()
    settings = Settings(
        model_provider="groq",
        development_agent_provider="groq",
        default_model_profile="groq",
        model_max_retries=0,
    )
    gateway = ModelGateway(
        GroqProvider("test-key"),
        settings=settings,
        catalog=catalog,
        provider_catalog=provider_catalog,
    )

    with pytest.raises(ProviderError) as error:
        await gateway.complete([{"role": "user", "content": "x"}], profile="groq", allow_fallback=False)

    assert error.value.code == "all_approved_models_unavailable"
    assert error.value.category == "empty_response"
    assert "empty_response" in str(error.value)


@pytest.mark.asyncio
async def test_gateway_preserves_nonempty_truncated_response(monkeypatch):
    message = SimpleNamespace(content="partial but visible answer", tool_calls=[])
    monkeypatch.setitem(
        __import__("sys").modules,
        "litellm",
        SimpleNamespace(completion=lambda **_: _response(message, finish_reason="length")),
    )
    catalog, provider_catalog = _catalog()
    settings = Settings(
        model_provider="groq",
        development_agent_provider="groq",
        default_model_profile="groq",
        model_max_retries=0,
    )
    gateway = ModelGateway(
        GroqProvider("test-key"),
        settings=settings,
        catalog=catalog,
        provider_catalog=provider_catalog,
    )

    result = await gateway.complete([{"role": "user", "content": "x"}], profile="groq", allow_fallback=False)

    assert result.content == "partial but visible answer"
    assert result.usage.total_tokens == 28
