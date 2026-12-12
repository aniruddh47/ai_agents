"""Central model gateway with normalized provider errors and safe retries."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from time import perf_counter
from typing import Any, Callable

from backend.core.config import ModelCatalog, ProviderCatalog, Settings, get_model_catalog, get_provider_catalog, get_settings
from backend.core.exceptions import ConfigurationError, InvalidModelResponseError, ProviderError
from backend.core.schemas import ModelResponse, ProviderRequest, ProviderResponse
from backend.core.security import redact_secrets

from .adapters import LLMAdapter, NormalizedResponse
from .base_provider import BaseProvider
from .errors import classify_provider_error
from .groq_provider import GroqProvider

logger = logging.getLogger(__name__)


def _safe_reason(error: BaseException) -> str:
    return " ".join(redact_secrets(str(error)).split())[:240]


def _compact_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep instructions and the most recent tool exchange within the window."""
    if len(messages) <= 10:
        return messages
    system = [item for item in messages if item.get("role") == "system"][:1]
    rest = [item for item in messages if item.get("role") != "system"]
    compacted = system + rest[-8:]
    if len(rest) > 8:
        compacted.insert(1 if system else 0, {
            "role": "user",
            "content": "Earlier tool output was compacted. Re-read files when needed; preserve the task and acceptance criteria.",
        })
    return compacted


class ModelGateway:
    def __init__(
        self,
        provider: BaseProvider | LLMAdapter | None = None,
        *,
        settings: Settings | None = None,
        catalog: ModelCatalog | None = None,
        provider_catalog: ProviderCatalog | None = None,
        checkpoint_callback: Callable[[str, str], None] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.catalog = catalog or get_model_catalog()
        self.provider_catalog = provider_catalog or get_provider_catalog()
        self.provider = provider or self._build_configured_provider()
        self.checkpoint_callback = checkpoint_callback
        self._health_cache: tuple[float, dict[str, Any]] | None = None

    def _build_configured_provider(self) -> BaseProvider:
        """Build the configured adapter without leaking provider logic out.

        Groq is the only live adapter registered in Phase 0. The registry
        boundary means future adapters can be added here without changing
        agent workflows or the gateway contract, while unknown providers fail
        closed instead of silently activating a new service.
        """
        provider_name = self.settings.model_provider.strip().lower()
        if provider_name == GroqProvider.name:
            return GroqProvider(self.settings.groq_api_key)
        raise ConfigurationError(f"No enabled adapter is registered for provider: {provider_name}")

    @property
    def provider_name(self) -> str:
        return str(getattr(self.provider, "name", self.settings.model_provider)).lower()

    @property
    def is_live_provider(self) -> bool:
        return bool(getattr(self.provider, "is_live", True))

    @property
    def model_id(self) -> str:
        profile = self.catalog.profile(self.settings.default_model_profile)
        return profile.model_id

    def select_profile(self, profile: str | None) -> str:
        selected = profile or self.settings.default_model_profile
        selected_profile = self.catalog.profile(selected)
        configured_provider = self.settings.model_provider.strip().lower()
        if selected_profile.provider.strip().lower() != configured_provider:
            raise ConfigurationError(
                f"Model profile provider mismatch: {selected_profile.provider} != {configured_provider}"
            )
        return selected

    def _candidates(self, selected_profile: str, allow_fallback: bool, *, require_tools: bool = False) -> list[Any]:
        primary = self.catalog.profile(selected_profile)
        candidates = [primary]
        if not allow_fallback:
            return candidates
        for fallback_name in ("general", "reasoning", "coding", "planning"):
            fallback = self.catalog.profiles.get(fallback_name)
            if not fallback or fallback.model_id == primary.model_id:
                continue
            if not fallback.approved or fallback.model_id not in self.catalog.approved_models:
                continue
            if fallback.provider.lower() != self.settings.model_provider.lower():
                continue
            provider_config = self.provider_catalog.config_for(fallback.model_id)
            if provider_config is not None and not provider_config.approved_for_repo_code:
                continue
            if provider_config is not None and require_tools and not provider_config.supports_tools:
                continue
            if all(item.model_id != fallback.model_id for item in candidates):
                candidates.append(fallback)
        return candidates

    async def _invoke(
        self,
        messages: list[dict[str, Any]],
        *,
        model_id: str,
        response_format: dict[str, Any] | None,
        tools: list[dict[str, Any]] | None,
        tool_choice: dict[str, Any] | str | None,
    ) -> ProviderResponse:
        limits = {
            "model_id": model_id,
            "timeout": self.settings.model_timeout,
            "response_format": response_format,
            "tool_choice": tool_choice,
        }
        if isinstance(self.provider, LLMAdapter):
            normalized: NormalizedResponse = await self.provider.generate(messages, tools, limits)
            if normalized.error:
                raise normalized.error
            return ProviderResponse(
                content=normalized.text,
                model=model_id,
                usage=normalized.usage,
                tool_calls=normalized.tool_calls,
            )
        try:
            return await self.provider.complete(
                ProviderRequest(
                    model_id=model_id,
                    messages=messages,
                    response_format=response_format,
                    tools=tools,
                    tool_choice=tool_choice,
                    timeout=self.settings.model_timeout,
                )
            )
        except Exception as exc:
            raise classify_provider_error(exc) from exc

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        profile: str | None = None,
        response_format: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: dict[str, Any] | str | None = None,
        allow_fallback: bool = True,
        limits: dict[str, Any] | None = None,
        checkpoint_callback: Callable[[str, str], None] | None = None,
    ) -> ModelResponse:
        del limits  # reserved for adapter-specific future budgets
        selected_profile = self.select_profile(profile)
        primary_config = self.provider_catalog.config_for(self.catalog.profile(selected_profile).model_id)
        if primary_config is not None and not primary_config.approved_for_repo_code:
            raise ConfigurationError(f"Provider is not approved for repository code: {primary_config.name}")
        if primary_config is not None and tools and not primary_config.supports_tools:
            raise ConfigurationError(f"Provider does not support tool calls: {primary_config.name}")
        candidates = self._candidates(selected_profile, allow_fallback, require_tools=bool(tools))
        errors: list[ProviderError] = []
        request_messages = list(messages)
        for candidate_index, candidate in enumerate(candidates):
            candidate_format = response_format
            candidate_tools = tools
            bad_request_fix_used = False
            compacted = False
            malformed_corrections = 0
            # ``model_max_retries`` is the number of retries after the first
            # request. Keep the total bounded to four attempts.
            max_attempts = min(4, max(1, int(self.settings.model_max_retries) + 1))
            for attempt in range(max_attempts):
                started = perf_counter()
                try:
                    response = await self._invoke(
                        request_messages,
                        model_id=candidate.model_id,
                        response_format=candidate_format,
                        tools=candidate_tools,
                        tool_choice=tool_choice,
                    )
                    self._validate_tool_calls(response.tool_calls)
                    structured = None
                    if candidate_format and candidate_format.get("type") == "json_object":
                        try:
                            structured = json.loads(response.content)
                        except json.JSONDecodeError as exc:
                            raise InvalidModelResponseError("Model returned invalid JSON", code="malformed_tool_call") from exc
                    return ModelResponse(
                        model_used=response.model,
                        content=response.content,
                        structured_data=structured,
                        tool_calls=response.tool_calls,
                        usage=response.usage,
                        latency_ms=(perf_counter() - started) * 1000,
                    )
                except Exception as exc:
                    normalized = classify_provider_error(exc)
                    errors.append(normalized)
                    logger.warning(
                        "Model attempt failed model_id=%s attempt=%d exception_type=%s message=%s",
                        candidate.model_id,
                        attempt + 1,
                        type(exc).__name__,
                        _safe_reason(normalized),
                    )
                    if normalized.category == "context_too_long" and not compacted:
                        request_messages = _compact_messages(request_messages)
                        compacted = True
                        continue
                    if normalized.category == "malformed_tool_call" and malformed_corrections < 2:
                        malformed_corrections += 1
                        request_messages.append({
                            "role": "user",
                            "content": f"Your previous tool call was invalid: {_safe_reason(normalized)}. Return one valid tool call with a JSON object of arguments.",
                        })
                        continue
                    if normalized.category == "bad_request" and not bad_request_fix_used:
                        if candidate_format is not None:
                            candidate_format = None
                            bad_request_fix_used = True
                            continue
                        if candidate_tools is not None:
                            candidate_tools = None
                            bad_request_fix_used = True
                            continue
                    if normalized.category == "rate_limited" and (normalized.retry_after_seconds or 0) > 60:
                        next_retry_at = time.time() + float(normalized.retry_after_seconds or 0)
                        raise ProviderError(
                            f"waiting_for_provider (retry in {normalized.retry_after_seconds:g}s)",
                            code="waiting_for_provider",
                            category="rate_limited",
                            retry_after_seconds=normalized.retry_after_seconds,
                            next_retry_at=next_retry_at,
                        ) from normalized
                    if self._retryable(normalized) and attempt + 1 < max_attempts:
                        delay = normalized.retry_after_seconds
                        if delay is None:
                            delay = min(2**attempt + random.uniform(0, 0.25), 4.0)
                        if delay <= 60:
                            await asyncio.sleep(delay)
                            continue
                    break
            if candidate_index + 1 < len(candidates):
                next_candidate = candidates[candidate_index + 1]
                callback = checkpoint_callback or self.checkpoint_callback
                if callback:
                    callback(next_candidate.model_id, "provider fallback")
                logger.warning("Switching approved model from %s to %s", candidate.model_id, next_candidate.model_id)

        last = errors[-1] if errors else ProviderError("No approved model candidates available", code="unknown")
        cause = getattr(last, "category", None) or "unknown"
        legacy = getattr(last, "legacy_code", None) or getattr(last, "code", "")
        alias = f" (cause: {legacy})" if legacy and legacy != cause and legacy in {"rate_limit", "network_unavailable", "model_timeout", "invalid_api_key"} else ""
        reason = _safe_reason(last)
        message = f"all_approved_models_unavailable (cause: {cause}{alias}: {reason})"
        raise ProviderError(message, code="all_approved_models_unavailable", category=cause) from last

    @staticmethod
    def _validate_tool_calls(tool_calls: list[dict[str, Any]]) -> None:
        for call in tool_calls:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict) or not function.get("name"):
                raise ProviderError("Provider returned a malformed tool call", code="malformed_tool_call", category="malformed_tool_call")
            arguments = function.get("arguments", "{}")
            if isinstance(arguments, str):
                try:
                    parsed = json.loads(arguments)
                except json.JSONDecodeError as exc:
                    raise ProviderError("Provider returned invalid tool arguments", code="malformed_tool_call", category="malformed_tool_call") from exc
                if not isinstance(parsed, dict):
                    raise ProviderError("Provider tool arguments must be an object", code="malformed_tool_call", category="malformed_tool_call")
            elif not isinstance(arguments, dict):
                raise ProviderError("Provider tool arguments must be an object", code="malformed_tool_call", category="malformed_tool_call")

    async def health_check(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._health_cache and now - self._health_cache[0] < 300:
            return self._health_cache[1]
        configured = sorted({profile.model_id for profile in self.catalog.profiles.values() if profile.approved})
        models: list[str] | None = None
        try:
            list_models = getattr(self.provider, "list_models", None)
            if callable(list_models):
                models = await list_models()
        except Exception as exc:
            normalized = classify_provider_error(exc)
            result = {"status": "error", "cause": normalized.category, "models": {model: False for model in configured}}
            self._health_cache = (now, result)
            return result
        if models is None:
            result = {"status": "unknown", "cause": "models_endpoint_unavailable", "models": {model: None for model in configured}}
        else:
            result = {"status": "ok" if all(model in models for model in configured) else "error", "cause": None, "models": {model: model in models for model in configured}}
            if result["status"] == "error":
                result["cause"] = "model_not_found"
        self._health_cache = (now, result)
        return result

    @staticmethod
    def _retryable(error: BaseException) -> bool:
        return getattr(error, "category", getattr(error, "code", "")) in {"rate_limited", "rate_limit", "timeout", "model_timeout", "network", "network_unavailable", "capacity", "stream_interrupted"}
