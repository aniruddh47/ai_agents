"""Central model gateway with allowlisting, retries, fallback, and telemetry."""

import asyncio
import json
import logging
import hashlib
from time import perf_counter
from typing import Any

from backend.core.config import ModelCatalog, ModelProfile, Settings, get_model_catalog, get_settings
from backend.core.exceptions import ConfigurationError, InvalidModelResponseError, ProviderError
from backend.core.schemas import ModelResponse, ProviderRequest
from backend.core.security import redact_secrets

from .base_provider import BaseProvider
from .groq_provider import GroqProvider
from .anthropic_provider import AnthropicProvider

logger = logging.getLogger(__name__)


def _safe_reason(error: Exception) -> str:
    """Return a short provider reason without leaking credentials or payloads."""

    message = " ".join(redact_secrets(str(error)).split())
    return message[:240]


def _cause_code(error: Exception) -> str:
    code = str(getattr(error, "code", "model_unavailable"))
    return {
        "missing_api_key": "invalid_api_key",
        "model_timeout": "timeout",
    }.get(code, code)


class ModelGateway:
    def __init__(
        self,
        provider: BaseProvider | None = None,
        *,
        settings: Settings | None = None,
        catalog: ModelCatalog | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.catalog = catalog or get_model_catalog()
        if self.settings.model_provider.lower() == "anthropic":
            self.catalog = self.catalog.model_copy(deep=True)
            for name, model_id, purpose in (
                ("claude-simple", self.settings.anthropic_simple_model, "Fast, affordable questions and small edits"),
                ("claude-complex", self.settings.anthropic_complex_model, "Complex coding, debugging, and architecture"),
            ):
                self.catalog.profiles[name] = ModelProfile(name=name, model_id=model_id, provider="anthropic", purpose=purpose)
                if model_id not in self.catalog.approved_models:
                    self.catalog.approved_models.append(model_id)
        self._injected_provider = provider is not None
        self.provider = provider or (AnthropicProvider(self.settings.anthropic_api_key) if self.settings.model_provider.lower() == "anthropic" else GroqProvider(self.settings.groq_api_key))
        self.usage_service = None
        self._response_cache: dict[str, tuple[float, ModelResponse]] = {}

    def select_profile(self, profile: str | None) -> str:
        selected = profile or self.settings.default_model_profile
        if self.settings.model_provider.lower() == "anthropic" and not self._injected_provider:
            if selected in {"general", "planning", "claude-simple"}:
                selected = "claude-simple"
            elif selected in {"coding", "reasoning", "claude-complex"}:
                selected = "claude-complex"
        selected_profile = self.catalog.profile(selected)
        if selected_profile.provider.lower() != self.settings.model_provider.lower():
            raise ConfigurationError(f"Profile provider {selected_profile.provider} does not match configured provider {self.settings.model_provider}")
        return selected

    @property
    def provider_name(self) -> str:
        return self.settings.model_provider.lower()

    def route_profile(self, task: str, requested_profile: str | None = None) -> str:
        """Keep explicit selections; cheaply route Auto requests by task shape."""
        if requested_profile and requested_profile != "auto":
            if self.settings.model_provider.lower() == "anthropic" and not self._injected_provider:
                selected = "claude-complex" if requested_profile in {"coding", "reasoning", "claude-complex"} else "claude-simple"
                self.select_profile(selected)
                return selected
            self.select_profile(requested_profile)
            return requested_profile
        text = " ".join(task.casefold().split())
        if len(text) > 1_200 or any(term in text for term in ("multi-file", "multiple files", "across the project", "architecture", "migrate", "refactor", "end-to-end", "complex")):
            preferred = "claude-complex" if self.settings.model_provider.lower() == "anthropic" else "reasoning"
        elif any(term in text for term in ("implement", "fix", "edit", "change", "update", "create", "code", "bug", "test")):
            preferred = "claude-complex" if self.settings.model_provider.lower() == "anthropic" else "coding"
        else:
            preferred = "claude-simple" if self.settings.model_provider.lower() == "anthropic" else "general"
        if preferred in self.catalog.profiles and self.catalog.profiles[preferred].approved:
            return self.select_profile(preferred)
        fallback = self.settings.default_model_profile
        return self.select_profile(fallback)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        profile: str | None = None,
        response_format: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: dict[str, Any] | str | None = None,
        allow_fallback: bool = True,
    ) -> ModelResponse:
        selected_profile = self.select_profile(profile)
        primary = self.catalog.profile(selected_profile)
        if self.settings.model_provider.lower() == "anthropic" and not self._injected_provider:
            model_id = self.settings.anthropic_complex_model if selected_profile == "claude-complex" else self.settings.anthropic_simple_model
            primary = primary.model_copy(update={"model_id": model_id})
        safe_cache_key = self._safe_response_key(messages, selected_profile, primary.model_id)
        if safe_cache_key:
            cached = self._cached_response(safe_cache_key)
            if cached:
                if self.usage_service:
                    self.usage_service.record(primary.model_id, input_tokens=0, output_tokens=0, api_call=False, cache_hit=True)
                return cached
        max_tokens = self._max_tokens(selected_profile) if primary.provider.lower() == "anthropic" else 2048
        self._check_budget(primary, messages, max_tokens)
        candidates = [primary]
        if allow_fallback:
            for fallback_name in ("general", "reasoning"):
                fallback = self.catalog.profiles.get(fallback_name)
                if (
                    fallback
                    and fallback.model_id != primary.model_id
                    and fallback.approved
                    and fallback.model_id in self.catalog.approved_models
                    and fallback.provider.lower() == "groq"
                ):
                    candidates.append(fallback)

        errors: list[Exception] = []
        for candidate in candidates:
            if errors and getattr(errors[-1], "code", "") == "request_too_large":
                break
            for attempt in range(self.settings.model_max_retries + 1):
                started = perf_counter()
                try:
                    candidate_provider = self._provider_for(candidate)
                    if candidate.provider.lower() == "anthropic" and not self._injected_provider:
                        candidate = candidate.model_copy(update={"model_id": self.settings.anthropic_complex_model if selected_profile == "claude-complex" else self.settings.anthropic_simple_model})
                    provider_response = await candidate_provider.complete(
                        ProviderRequest(
                            model_id=candidate.model_id,
                            messages=messages if candidate.provider.lower() == "anthropic" else [{key: value for key, value in message.items() if key != "_cache_prefix"} for message in messages],
                            response_format=response_format,
                            tools=tools,
                            tool_choice=tool_choice,
                            timeout=self.settings.model_timeout,
                            max_tokens=max_tokens if candidate.provider.lower() == "anthropic" else 2048,
                        )
                    )
                    if candidate.provider.lower() == "anthropic" and self.usage_service:
                        self.usage_service.record(candidate.model_id, input_tokens=provider_response.usage.prompt_tokens, output_tokens=provider_response.usage.completion_tokens, cache_creation_tokens=provider_response.usage.cache_creation_tokens, cache_read_tokens=provider_response.usage.cache_read_tokens)
                    structured = None
                    if response_format and response_format.get("type") == "json_object":
                        try:
                            structured = json.loads(provider_response.content)
                        except json.JSONDecodeError as exc:
                            raise InvalidModelResponseError("Model returned invalid JSON") from exc
                    result = ModelResponse(
                        model_used=provider_response.model,
                        content=provider_response.content,
                        structured_data=structured,
                        tool_calls=provider_response.tool_calls,
                        usage=provider_response.usage,
                        latency_ms=(perf_counter() - started) * 1000,
                    )
                    if safe_cache_key:
                        self._response_cache[safe_cache_key] = (asyncio.get_running_loop().time() + 300, result)
                    return result
                except Exception as exc:
                    errors.append(exc)
                    logger.warning(
                        "Model attempt failed model_id=%s attempt=%d exception_type=%s message=%s",
                        candidate.model_id,
                        attempt + 1,
                        type(exc).__name__,
                        _safe_reason(exc),
                    )
                    if attempt < self.settings.model_max_retries and self._retryable(exc):
                        await asyncio.sleep(min(0.25 * (2**attempt), 1.0))
                        continue
                    break

        # Never reveal provider credentials or raw provider exception payloads.
        last = errors[-1] if errors else ProviderError("No model candidates available")
        if getattr(last, "code", "") == "request_too_large":
            raise last
        cause = _cause_code(last)
        reason = _safe_reason(last)
        cause_detail = f"{cause}: {reason}" if reason else cause
        raise ProviderError(
            f"all_approved_models_unavailable (cause: {cause_detail})",
            code="all_approved_models_unavailable",
        ) from last

    async def stream(self, messages: list[dict[str, Any]], *, profile: str | None = None):
        """Yield response text from the selected approved provider model."""
        selected_profile = self.select_profile(profile)
        candidate = self.catalog.profile(selected_profile)
        if self.settings.model_provider.lower() == "anthropic" and not self._injected_provider:
            candidate = candidate.model_copy(update={"model_id": self.settings.anthropic_complex_model if selected_profile == "claude-complex" else self.settings.anthropic_simple_model})
        provider = self._provider_for(candidate)
        cache_key = self._safe_response_key(messages, selected_profile, candidate.model_id)
        if cache_key:
            cached = self._cached_response(cache_key)
            if cached:
                if self.usage_service:
                    self.usage_service.record(candidate.model_id, input_tokens=0, output_tokens=0, api_call=False, cache_hit=True)
                if cached.content:
                    yield cached.content
                return
        max_tokens = self._max_tokens(selected_profile) if candidate.provider.lower() == "anthropic" else 2048
        self._check_budget(candidate, messages, max_tokens)
        request_messages = messages if candidate.provider.lower() == "anthropic" else [{key: value for key, value in message.items() if key != "_cache_prefix"} for message in messages]
        request = ProviderRequest(model_id=candidate.model_id, messages=request_messages, timeout=self.settings.model_timeout, max_tokens=max_tokens)
        collected = []
        async for part in provider.stream(request):
            collected.append(part)
            yield part
        if cache_key:
            response = ModelResponse(model_used=candidate.model_id, content="".join(collected), latency_ms=0)
            self._response_cache[cache_key] = (asyncio.get_running_loop().time() + 300, response)
        if candidate.provider.lower() == "anthropic" and self.usage_service:
            usage = getattr(provider, "last_stream_usage", None)
            if usage:
                self.usage_service.record(candidate.model_id, input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens, cache_creation_tokens=usage.cache_creation_tokens, cache_read_tokens=usage.cache_read_tokens)

    def _provider_for(self, profile):
        # Keep one configured provider client and its connection pool for the app lifetime.
        if profile.provider.lower() != self.settings.model_provider.lower() and not self._injected_provider:
            raise ConfigurationError(f"Profile provider {profile.provider} does not match configured provider {self.settings.model_provider}")
        return self.provider

    def _cached_response(self, key: str):
        now = asyncio.get_running_loop().time()
        for expired in [item for item, (expires, _) in self._response_cache.items() if expires <= now]:
            self._response_cache.pop(expired, None)
        cached = self._response_cache.get(key)
        return cached[1] if cached else None

    def _max_tokens(self, profile_name: str) -> int:
        return min(2048, self.settings.anthropic_max_tokens) if profile_name == "claude-simple" else self.settings.anthropic_max_tokens

    def _check_budget(self, profile, messages, max_tokens: int):
        if profile.provider.lower() != "anthropic" or not self.usage_service:
            return
        summary = self.usage_service.summary()
        budget = summary["budget"]
        if summary["daily_limit_reached"] or summary["monthly_limit_reached"]:
            raise ProviderError("Claude API spending limit reached", code="spending_limit_reached")
        rates = self.usage_service.pricing.get(profile.model_id, {})
        estimated_input = sum(len(str(item.get("content", ""))) for item in messages) // 4
        estimated_cost = (estimated_input * rates.get("input", 0) + max_tokens * rates.get("output", 0)) / 1_000_000
        if budget["daily_limit"] and summary["today"]["cost_usd"] + estimated_cost > budget["daily_limit"]:
            raise ProviderError("Claude API daily spending limit would be exceeded", code="spending_limit_reached")
        if budget["monthly_limit"] and summary["month"]["cost_usd"] + estimated_cost > budget["monthly_limit"]:
            raise ProviderError("Claude API monthly spending limit would be exceeded", code="spending_limit_reached")

    @staticmethod
    def _safe_response_key(messages, profile, model_id):
        if len(messages) != 1 or messages[0].get("role") != "user":
            return None
        text = str(messages[0].get("content", "")).strip()
        if len(text) > 500 or any(term in text.casefold() for term in ("my ", "this ", "current", "project", "file", "code", "debug", "implement", "fix", "change", "create", "latest", "context", "version", "mantis", "workspace", "repository", "github", "claude")):
            return None
        if not any(text.casefold().startswith(prefix) for prefix in ("what is ", "define ", "explain ")):
            return None
        digest = hashlib.sha256(f"{profile}:{model_id}:{text.casefold()}".encode()).hexdigest()
        return digest

    @staticmethod
    def _retryable(error: Exception) -> bool:
        return getattr(error, "code", "") in {"model_timeout", "provider_request_failed"}

