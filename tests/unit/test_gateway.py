import pytest

from backend.core.exceptions import ConfigurationError, ModelTimeoutError, ProviderError, RateLimitError, UnauthorizedModelError
from backend.core.config import ModelCatalog, ModelProfile, get_model_catalog
from backend.core.schemas import ProviderRequest, ProviderResponse
from backend.providers.base_provider import BaseProvider
from backend.providers.groq_provider import GroqProvider
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway


@pytest.mark.asyncio
async def test_gateway_selects_configured_profile(mock_gateway):
    response = await mock_gateway.complete([{"role": "user", "content": "plan"}], profile="planning")
    assert response.model_used == "openai/gpt-oss-20b"
    assert mock_gateway.provider.calls[-1].model_id == "openai/gpt-oss-20b"


@pytest.mark.asyncio
async def test_gateway_returns_structured_json(mock_gateway):
    response = await mock_gateway.complete(
        [{"role": "user", "content": "json"}],
        response_format={"type": "json_object"},
    )
    assert response.structured_data == {"status": "ok", "message": "Mock response"}


@pytest.mark.asyncio
async def test_gateway_propagates_explicit_tool_choice(mock_gateway):
    choice = {"type": "function", "function": {"name": "record_benchmark"}}
    await mock_gateway.complete(
        [{"role": "user", "content": "call the tool"}],
        tools=[{"type": "function", "function": {"name": "record_benchmark"}}],
        tool_choice=choice,
    )
    assert mock_gateway.provider.calls[-1].tool_choice == choice


def test_gateway_rejects_unapproved_profile(mock_gateway):
    with pytest.raises(ConfigurationError):
        mock_gateway.select_profile("not-approved")


def test_gateway_rejects_profile_using_unapproved_model(catalog):
    catalog.profiles["unapproved"] = ModelProfile(
        name="unapproved", model_id="unapproved/provider-model", purpose="invalid", approved=True
    )
    with pytest.raises(UnauthorizedModelError):
        ModelGateway(MockProvider(), catalog=catalog).select_profile("unapproved")


def test_gateway_rejects_non_groq_provider(settings, catalog):
    settings = settings.model_copy(update={"model_provider": "openrouter"})
    with pytest.raises(ConfigurationError):
        ModelGateway(MockProvider(), settings=settings, catalog=catalog).select_profile("general")


def test_groq_does_not_fall_back_to_anthropic_by_default(settings):
    live_settings = settings.model_copy(update={
        "model_provider": "groq",
        "development_agent_provider": "groq",
        "groq_api_key": "configured-for-test",
        "anthropic_cross_provider_fallback": False,
    })
    gateway = ModelGateway(settings=live_settings, catalog=get_model_catalog())

    candidates = gateway._candidates(gateway.select_profile("groq"), allow_fallback=True)

    assert [candidate.provider for candidate in candidates] == ["groq"]


def test_auto_profile_stays_on_configured_groq_provider(settings):
    live_settings = settings.model_copy(update={
        "model_provider": "groq",
        "development_agent_provider": "groq",
        "groq_api_key": "configured-for-test",
        "anthropic_cross_provider_fallback": False,
    })
    gateway = ModelGateway(settings=live_settings, catalog=get_model_catalog())

    selected = gateway.resolve_profile("auto", {"task": "Explain what b.py does", "intent": "question"})

    assert selected == "groq"


def test_groq_rejects_explicit_anthropic_profile(settings):
    live_settings = settings.model_copy(update={
        "model_provider": "groq",
        "development_agent_provider": "groq",
        "groq_api_key": "configured-for-test",
        "anthropic_cross_provider_fallback": False,
    })
    gateway = ModelGateway(settings=live_settings, catalog=get_model_catalog())

    with pytest.raises(ConfigurationError, match="Model profile provider mismatch: anthropic != groq"):
        gateway.select_profile("sonnet")


@pytest.mark.asyncio
async def test_gateway_runs_agent_contract_with_non_groq_mock_profile(settings, catalog):
    catalog.profiles["mock"] = ModelProfile(
        name="mock", model_id="mock/model", provider="mock", purpose="offline compatibility test"
    )
    catalog.approved_models.append("mock/model")
    settings = settings.model_copy(update={"model_provider": "mock", "default_model_profile": "mock"})
    gateway = ModelGateway(MockProvider(response_text="provider-neutral"), settings=settings, catalog=catalog)

    response = await gateway.complete([{"role": "user", "content": "offline"}], profile="mock", allow_fallback=False)

    assert gateway.provider_name == "mock"
    assert response.content == "provider-neutral"
    assert response.model_used == "mock/model"


@pytest.mark.asyncio
async def test_mock_provider_does_not_need_credentials(mock_gateway):
    response = await mock_gateway.complete([{"role": "user", "content": "offline"}])
    assert response.content == "Mock response"


@pytest.mark.asyncio
async def test_managed_live_gateway_never_returns_mock_after_provider_failure(settings, monkeypatch):
    live_settings = settings.model_copy(update={
        "model_provider": "anthropic",
        "development_agent_provider": "anthropic",
        "anthropic_api_key": "configured-for-test",
        "anthropic_live_calls_enabled": True,
        "allow_paid_models": True,
    })
    gateway = ModelGateway(settings=live_settings, catalog=get_model_catalog())

    async def fail_live_call(*args, **kwargs):
        raise ProviderError("provider unavailable", code="network", category="network")

    monkeypatch.setattr(gateway, "_invoke", fail_live_call)
    with pytest.raises(ProviderError) as error:
        await gateway.complete(
            [{"role": "user", "content": "live request"}],
            profile="sonnet",
            allow_fallback=False,
        )

    assert error.value.code == "all_approved_models_unavailable"
    assert "Mock response" not in str(error.value)
    assert gateway._allow_mock_fallback is False


@pytest.mark.asyncio
async def test_missing_groq_key_is_a_clear_live_configuration_error(settings):
    live_settings = settings.model_copy(update={
        "model_provider": "groq",
        "development_agent_provider": "groq",
        "groq_api_key": None,
        "anthropic_live_calls_enabled": True,
        "allow_paid_models": True,
    })
    gateway = ModelGateway(settings=live_settings, catalog=get_model_catalog())

    with pytest.raises(ProviderError) as error:
        await gateway.complete(
            [{"role": "user", "content": "live request"}],
            profile="groq",
            allow_fallback=False,
        )

    assert "GROQ_API_KEY is not configured" in str(error.value)
    assert "Mock response" not in str(error.value)


class FailingThenMockProvider(BaseProvider):
    def __init__(self, failures: int, error: Exception):
        self.failures = failures
        self.error = error
        self.calls = []

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        self.calls.append(request)
        if self.failures:
            self.failures -= 1
            raise self.error
        return ProviderResponse(content="recovered", model=request.model_id)


@pytest.mark.asyncio
async def test_gateway_falls_back_to_second_approved_model(settings, catalog):
    provider = FailingThenMockProvider(1, RateLimitError("limited"))
    gateway = ModelGateway(provider, settings=settings, catalog=catalog)
    response = await gateway.complete([{"role": "user", "content": "fallback"}], profile="coding")
    assert response.model_used == "openai/gpt-oss-20b"
    assert [call.model_id for call in provider.calls] == ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
    assert response.provider_metadata["fallback_used"] is True
    assert response.provider_metadata["fallback_reason"] == "rate_limited"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (ProviderError("network unavailable", code="network", category="network"), "network"),
        (ProviderError("usage quota exhausted", code="usage_limit", category="usage_limit"), "usage_limit"),
    ],
)
async def test_gateway_falls_back_only_for_transient_or_usage_limit_errors(settings, catalog, failure, reason):
    provider = FailingThenMockProvider(1, failure)
    gateway = ModelGateway(provider, settings=settings, catalog=catalog)

    response = await gateway.complete([{"role": "user", "content": "fallback"}], profile="coding")

    assert len(provider.calls) == 2
    assert response.provider_metadata["fallback_reason"] == reason


@pytest.mark.asyncio
async def test_gateway_does_not_fallback_for_bad_request(settings, catalog):
    provider = FailingThenMockProvider(1, ProviderError("invalid request", code="bad_request", category="bad_request"))
    gateway = ModelGateway(provider, settings=settings, catalog=catalog)

    with pytest.raises(ProviderError) as error:
        await gateway.complete([{"role": "user", "content": "no fallback"}], profile="coding")

    assert error.value.code == "all_approved_models_unavailable"
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_gateway_standardizes_invalid_credentials(settings, catalog):
    provider = FailingThenMockProvider(99, ProviderError("bad key", code="missing_api_key"))
    gateway = ModelGateway(provider, settings=settings, catalog=catalog)
    with pytest.raises(ProviderError) as error:
        await gateway.complete([{"role": "user", "content": "live"}])
    assert error.value.code == "all_approved_models_unavailable"


@pytest.mark.asyncio
async def test_groq_provider_rejects_missing_api_key():
    with pytest.raises(ProviderError) as error:
        await GroqProvider(None).complete(ProviderRequest(model_id="qwen/qwen3.8-27b", messages=[{"role": "user", "content": "x"}]))
    assert error.value.code == "missing_api_key"


@pytest.mark.asyncio
async def test_gateway_standardizes_timeout(settings, catalog):
    provider = FailingThenMockProvider(99, ModelTimeoutError("timeout"))
    gateway = ModelGateway(provider, settings=settings, catalog=catalog)
    with pytest.raises(ProviderError) as error:
        await gateway.complete([{"role": "user", "content": "slow"}])
    assert error.value.code == "all_approved_models_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "cause"),
    [
        (RateLimitError("Groq rate limit reached"), "rate_limit"),
        (ProviderError("Groq authentication failed", code="invalid_api_key"), "invalid_api_key"),
        (ProviderError("Groq model not found", code="model_not_found"), "model_not_found"),
        (ModelTimeoutError("request timed out"), "timeout"),
        (ProviderError("Groq request rejected: invalid response format", code="bad_request"), "bad_request"),
        (ProviderError("Groq network unavailable: all connection attempts failed", code="network_unavailable"), "network_unavailable"),
    ],
)
async def test_gateway_surfaces_approved_model_failure_cause(settings, catalog, failure, cause):
    settings = settings.model_copy(update={"model_max_retries": 0})
    gateway = ModelGateway(MockProvider(scripted_responses=[failure]), settings=settings, catalog=catalog)

    with pytest.raises(ProviderError) as error:
        await gateway.complete([{"role": "user", "content": "diagnose"}], allow_fallback=False)

    assert error.value.code == "all_approved_models_unavailable"
    assert f"cause: {cause}" in str(error.value)

