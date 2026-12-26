"""Central model gateway with normalized provider errors and safe retries."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from time import perf_counter
from typing import Any, Callable

from backend.core.config import ModelCatalog, ModelProfile, ProviderCatalog, Settings, get_model_catalog, get_provider_catalog, get_settings
from backend.core.exceptions import ConfigurationError, InvalidModelResponseError, ProviderError
from backend.core.schemas import ModelResponse, ProviderRequest, ProviderResponse
from backend.core.security import redact_secrets
from backend.services.model_router import TaskComplexityRouter
from backend.services.spending_manager import SpendingManager
from backend.services.conversation_context import compact_conversation, compact_conversation_with_tokens, estimate_tokens, preferred_input_budget
from backend.services.context_bundle import RequiredContextTooLarge

from .adapters import LLMAdapter, NormalizedResponse
from .anthropic_provider import AnthropicProvider
from .base_provider import BaseProvider
from .errors import classify_provider_error
from .groq_provider import GroqProvider
from .mock_provider import MockProvider

logger = logging.getLogger(__name__)


FALLBACK_ERROR_CATEGORIES = frozenset({"network", "rate_limited", "budget", "usage_limit"})


def _safe_reason(error: BaseException) -> str:
    return " ".join(redact_secrets(str(error)).split())[:240]


def _compact_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Legacy recovery hook; protocol-safe compaction is applied proactively."""
    from backend.services.conversation_context import compact_conversation, estimate_tokens
    return compact_conversation(messages, budget=max(1, estimate_tokens(messages) * 3 // 4))


class ModelGateway:
    def __init__(
        self,
        provider: BaseProvider | LLMAdapter | None = None,
        *,
        settings: Settings | None = None,
        catalog: ModelCatalog | None = None,
        provider_catalog: ProviderCatalog | None = None,
        checkpoint_callback: Callable[[str, str], None] | None = None,
        spending_manager: SpendingManager | None = None,
        model_router: TaskComplexityRouter | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        legacy_provider = self.settings.model_provider.strip().lower()
        if legacy_provider not in {"anthropic", "groq", "mock"}:
            raise ConfigurationError(f"Unsupported legacy provider configuration: {legacy_provider}")
        self.catalog = catalog or get_model_catalog()
        self.provider_catalog = provider_catalog or get_provider_catalog()
        # MockProvider is an explicit offline/test provider only. A live
        # application gateway must surface provider failures instead of
        # returning a fabricated answer.
        self._managed_provider = provider is None
        self._allow_mock_fallback = False
        self.provider = provider or self._build_configured_provider()
        self.checkpoint_callback = checkpoint_callback
        self.model_router = model_router or TaskComplexityRouter()
        self.spending_manager = spending_manager or SpendingManager(self.settings)
        self.optimization_metrics = None
        self._health_cache: tuple[float, dict[str, Any]] | None = None

    def _build_configured_provider(self) -> BaseProvider:
        """Build the configured adapter without leaking provider logic out.

        Anthropic is the only live provider enabled for the A06 development
        agent. Groq remains available only as an explicitly configured legacy
        adapter; unknown providers fail closed instead of silently activating
        a new service.
        """
        provider_name = self.settings.development_agent_provider.strip().lower()
        if provider_name == "anthropic":
            return AnthropicProvider(self.settings.anthropic_api_key)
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
        profile = self.catalog.alias(self.settings.development_agent_model)
        return profile.model_id

    def select_profile(self, profile: str | None) -> str:
        selected = profile or self.settings.default_model_profile
        selected_profile = self.catalog.alias(selected)
        # The configured provider is the default, not a lock. Auto routing may
        # select another approved provider when its credentials are available.
        if self._managed_provider and self.is_live_provider:
            provider_config = self.provider_catalog.config_for(selected_profile.model_id)
            if provider_config is None or not provider_config.approved_for_repo_code:
                raise ConfigurationError(f"No approved provider is registered for model profile: {selected_profile.name}")
        return selected_profile.name

    def _provider_is_available(self, provider_name: str) -> bool:
        """Check a live provider without exposing any secret values."""
        if not self._managed_provider or not self.is_live_provider:
            return True
        normalized = provider_name.strip().lower()
        if normalized == "anthropic":
            return bool(self.settings.anthropic_live_calls_enabled and self.settings.anthropic_api_key)
        if normalized == "groq":
            return bool(self.settings.groq_api_key)
        return False

    def profile_available(self, profile: ModelProfile) -> bool:
        """Public availability check used by the VS Code model picker."""
        return profile.approved and profile.enabled and self._provider_is_available(profile.provider)

    def resolve_profile(self, profile: str | None, metadata: dict[str, Any] | None = None) -> str:
        requested = (profile or self.settings.default_model_profile or self.settings.development_agent_model).strip().lower()
        if requested != "auto":
            return self.select_profile(requested)
        decision = self.model_router.route(
            "auto",
            str((metadata or {}).get("task", "")),
            intent=(metadata or {}).get("intent"),
            context_metadata=(metadata or {}).get("context_metadata"),
            previous_failures=int((metadata or {}).get("previous_failures", 0) or 0),
        )
        # Auto must not select a configured-but-credentialless provider.
        for candidate in (decision.selected, "sonnet", "haiku", "groq", "general", "reasoning", "coding", "planning"):
            selected = self.catalog.profiles.get(candidate)
            if selected and self.profile_available(selected):
                return self.select_profile(candidate)
        raise ConfigurationError("No approved model provider is configured for Auto mode.")

    def _candidates(self, selected_profile: str, allow_fallback: bool, *, require_tools: bool = False) -> list[Any]:
        primary = self.catalog.profile(selected_profile)
        candidates = [primary]
        if not allow_fallback:
            return candidates
        for fallback_name in ("general", "reasoning", "coding", "planning", "groq", "groq_fallback"):
            fallback = self.catalog.profiles.get(fallback_name)
            if not fallback or fallback.model_id == primary.model_id:
                continue
            if not fallback.approved or fallback.model_id not in self.catalog.approved_models:
                continue
            provider_config = self.provider_catalog.config_for(fallback.model_id)
            if provider_config is None or not provider_config.approved_for_repo_code:
                continue
            if require_tools and not provider_config.supports_tools:
                continue
            if all(item.model_id != fallback.model_id for item in candidates):
                candidates.append(fallback)
        # The public model catalog remains Claude-first. Add a provider-level
        # fallback profile for an approved alternate provider without forcing
        # users to select a Groq model in the UI.
        if self.is_live_provider and self.provider_name in {"anthropic", "groq"} and self.settings.anthropic_cross_provider_fallback:
            for provider_config in sorted(self.provider_catalog.providers, key=lambda item: item.priority):
                if provider_config.name.lower() == primary.provider.lower():
                    continue
                if not provider_config.approved_for_repo_code or (require_tools and not provider_config.supports_tools):
                    continue
                for model_id in provider_config.models:
                    if any(item.model_id == model_id for item in candidates):
                        continue
                    safe_name = provider_config.name.lower().replace("-", "_")
                    candidates.append(
                        ModelProfile(
                            name=f"{safe_name}_fallback",
                            model_id=model_id,
                            provider=provider_config.name,
                            purpose=f"Secondary fallback for {primary.name}",
                            max_output_tokens=32_768 if provider_config.name.lower() == "groq" else 8_192,
                            context_capacity=131_072,
                            supports_tools=provider_config.supports_tools,
                        )
                    )
                    # One healthy alternate provider is enough; its own model
                    # retry policy handles transient failures.
                    break
        return candidates

    def _provider_for_profile(self, profile: ModelProfile) -> BaseProvider | LLMAdapter:
        """Resolve the adapter that owns a candidate model."""
        if not self._managed_provider or not self.is_live_provider:
            return self.provider
        provider_config = self.provider_catalog.config_for(profile.model_id)
        provider_name = (provider_config.name if provider_config else profile.provider).strip().lower()
        if provider_name == self.provider_name:
            return self.provider
        if provider_name == "anthropic":
            return AnthropicProvider(self.settings.anthropic_api_key)
        if provider_name == "groq":
            return GroqProvider(self.settings.groq_api_key)
        raise ConfigurationError(f"No enabled adapter is registered for provider: {provider_name}")

    async def _invoke(
        self,
        messages: list[dict[str, Any]],
        *,
        model_id: str,
        response_format: dict[str, Any] | None,
        tools: list[dict[str, Any]] | None,
        tool_choice: dict[str, Any] | str | None,
        profile: Any | None = None,
        metadata: dict[str, Any] | None = None,
        provider: BaseProvider | LLMAdapter | None = None,
    ) -> ProviderResponse:
        active_provider = provider or self.provider
        limits = {
            "model_id": model_id,
            "timeout": self.settings.model_timeout,
            "response_format": response_format,
            "tool_choice": tool_choice,
            "max_tokens": getattr(profile, "max_output_tokens", None),
        }
        if isinstance(active_provider, LLMAdapter):
            normalized: NormalizedResponse = await active_provider.generate(messages, tools, limits)
            if normalized.error:
                raise normalized.error
            return ProviderResponse(
                content=normalized.text,
                model=model_id,
                usage=normalized.usage,
                tool_calls=normalized.tool_calls,
            )
        try:
            return await active_provider.complete(
                ProviderRequest(
                    model_id=model_id,
                    messages=messages,
                    response_format=response_format,
                    tools=tools,
                    tool_choice=tool_choice,
                    timeout=self.settings.model_timeout,
                    max_tokens=getattr(profile, "max_output_tokens", None),
                    metadata=dict(metadata or {}),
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
        context_bundle_factory: Callable[[Any, list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    ) -> ModelResponse:
        request_limits = dict(limits or {})
        selected_profile = self.resolve_profile(profile, request_limits)
        profile_metadata = self.catalog.profile(selected_profile)
        primary_config = self.provider_catalog.config_for(profile_metadata.model_id)
        if self.is_live_provider and primary_config is not None and not primary_config.approved_for_repo_code:
            raise ConfigurationError(f"Provider is not approved for repository code: {primary_config.name}")
        if self.is_live_provider and primary_config is not None and tools and not primary_config.supports_tools:
            raise ConfigurationError(f"Provider does not support tool calls: {primary_config.name}")
        # ``allow_fallback`` is the caller's Auto-vs-explicit policy. The
        # cross-provider setting only controls adding a different provider in
        # ``_candidates``; it must not disable approved same-provider tiers.
        candidates = self._candidates(selected_profile, allow_fallback, require_tools=bool(tools))
        errors: list[ProviderError] = []
        bundle_errors: list[RequiredContextTooLarge] = []
        fallback_history: list[dict[str, str]] = []
        request_messages = list(messages)
        uncompacted_request_messages = request_messages
        context_bundle_owned = bool(request_limits.get("context_bundle_owned"))
        # Fit before reservation/provider invocation. Keep all system messages,
        # the active request, tools, and complete tool-call/result groups.
        capacity = max(1, int(getattr(profile_metadata, "context_capacity", 200_000)))
        output_reserve = max(1, int(getattr(profile_metadata, "max_output_tokens", 8_192)))
        safety_margin = max(512, capacity // 100)
        input_before = estimate_tokens(request_messages, tools)
        hard_input_budget = max(1, capacity - output_reserve - safety_margin)
        preferred_budget, budget_category = preferred_input_budget(
            capacity,
            str(request_limits.get("task", "")),
            request_messages,
            output_reserve=output_reserve,
            safety_margin=safety_margin,
            estimated_input_tokens=input_before,
            budget_overrides=request_limits.get("context_budgets"),
        )
        # The adaptive target controls when history compaction starts. It does
        # not truncate protected content; the hard model limit remains the
        # final safety boundary for provider invocation.
        input_budget = hard_input_budget if context_bundle_owned else min(hard_input_budget, preferred_budget)
        unique_system_text: set[str] = set()
        duplicate_systems: list[dict[str, Any]] = []
        for item in request_messages:
            if item.get("role") == "system":
                content = str(item.get("content") or "")
                if content in unique_system_text:
                    duplicate_systems.append(item)
                else:
                    unique_system_text.add(content)
        compaction_attempted = False if context_bundle_owned else input_before > input_budget or bool(duplicate_systems)
        if compaction_attempted:
            request_messages, input_after = compact_conversation_with_tokens(
                request_messages, budget=input_budget, tools=tools, known_input_tokens=input_before,
            )
        else:
            input_after = input_before
        metrics = self.optimization_metrics
        workspace_id = request_limits.get("workspace_id")
        session_id = request_limits.get("session_id")
        if metrics is not None:
            duplicate_tokens = sum(estimate_tokens([item], []) for item in duplicate_systems)
            metrics.record_model_request(
                messages, request_messages, tools=tools, workspace_id=workspace_id,
                session_id=session_id, context_capacity=capacity, duplicate_tokens=duplicate_tokens,
                input_tokens_before=input_before, input_tokens_after=input_after,
                compaction_attempted=compaction_attempted,
                compaction_activated=request_messages is not uncompacted_request_messages,
                context_budget_target=input_budget,
                context_budget_category=budget_category,
            )
        for candidate_index, candidate in enumerate(candidates):
            candidate_messages = request_messages
            if candidate_index > 0 and context_bundle_factory is not None and context_bundle_owned:
                try:
                    candidate_messages = context_bundle_factory(candidate, request_messages)
                except RequiredContextTooLarge as exc:
                    bundle_errors.append(exc)
                    logger.warning(
                        "Ask context bundle does not fit fallback model_id=%s: %s",
                        candidate.model_id,
                        _safe_reason(exc),
                    )
                    continue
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
                reservation = None
                candidate_provider = self._provider_for_profile(candidate)
                candidate_provider_name = str(getattr(candidate_provider, "name", candidate.provider)).lower()
                try:
                    if candidate_provider_name == "anthropic" and getattr(candidate_provider, "is_live", True):
                        reservation = self.spending_manager.reserve(
                            candidate,
                            request_messages,
                            candidate_tools,
                            session_key=str(request_limits.get("session_key", "default")),
                            attempt=attempt + 1,
                        )
                    response = await self._invoke(
                        candidate_messages,
                        model_id=candidate.model_id,
                        response_format=candidate_format,
                        tools=candidate_tools,
                        tool_choice=tool_choice,
                        profile=candidate,
                        metadata=request_limits,
                        provider=candidate_provider,
                    )
                    response_metadata = {**response.provider_metadata, "provider": candidate_provider_name}
                    if fallback_history:
                        response_metadata.update(
                            {
                                "fallback_used": True,
                                "fallback_from": fallback_history[0]["from"],
                                "fallback_reason": fallback_history[0]["reason"],
                                "fallback_chain": fallback_history,
                            }
                        )
                    else:
                        response_metadata["fallback_used"] = False
                    if response_metadata:
                        self.spending_manager.record_provider_metadata(
                            candidate_provider_name,
                            response.model,
                            response_metadata,
                        )
                    self._validate_tool_calls(response.tool_calls)
                    if not str(response.content or "").strip() and not response.tool_calls:
                        raise InvalidModelResponseError(
                            "Provider returned no user-visible content",
                            code="empty_response",
                            category="empty_response",
                        )
                    structured = None
                    if candidate_format and candidate_format.get("type") == "json_object":
                        try:
                            structured = json.loads(response.content)
                        except json.JSONDecodeError as exc:
                            raise InvalidModelResponseError("Model returned invalid JSON", code="malformed_tool_call") from exc
                    if reservation is not None:
                        self.spending_manager.reconcile(
                            reservation,
                            candidate,
                            response.usage,
                            latency_ms=(perf_counter() - started) * 1000,
                        )
                    return ModelResponse(
                        model_used=response.model,
                        content=response.content,
                        structured_data=structured,
                        tool_calls=response.tool_calls,
                        usage=response.usage,
                        latency_ms=(perf_counter() - started) * 1000,
                        provider_metadata=response_metadata,
                    )
                except Exception as exc:
                    normalized = classify_provider_error(exc)
                    if reservation is not None:
                        self.spending_manager.reconcile(
                            reservation,
                            candidate,
                            None,
                            failed=True,
                            latency_ms=(perf_counter() - started) * 1000,
                            error=_safe_reason(normalized),
                        )
                    errors.append(normalized)
                    logger.warning(
                        "Model attempt failed model_id=%s attempt=%d exception_type=%s message=%s",
                        candidate.model_id,
                        attempt + 1,
                        type(exc).__name__,
                        _safe_reason(normalized),
                    )
                    if normalized.category == "context_too_long" and not compacted and not context_bundle_owned:
                        candidate_messages = _compact_messages(candidate_messages)
                        compacted = True
                        if metrics is not None:
                            metrics.record_retry(workspace_id=workspace_id, session_id=session_id)
                        continue
                    if normalized.category == "malformed_tool_call" and malformed_corrections < 2:
                        malformed_corrections += 1
                        request_messages = [*request_messages, {
                            "role": "user",
                            "content": f"Your previous tool call was invalid: {_safe_reason(normalized)}. Return one valid tool call with a JSON object of arguments.",
                        }]
                        if metrics is not None:
                            metrics.record_retry(workspace_id=workspace_id, session_id=session_id)
                        continue
                    if normalized.category == "bad_request" and not bad_request_fix_used:
                        if candidate_format is not None:
                            candidate_format = None
                            bad_request_fix_used = True
                            if metrics is not None:
                                metrics.record_retry(workspace_id=workspace_id, session_id=session_id)
                            continue
                        if candidate_tools is not None:
                            candidate_tools = None
                            bad_request_fix_used = True
                            if metrics is not None:
                                metrics.record_retry(workspace_id=workspace_id, session_id=session_id)
                            continue
                    if normalized.category in {"budget", "usage_limit", "auth", "configuration_error"}:
                        # Usage-limit failures may recover on an approved model;
                        # auth/configuration failures must not silently switch.
                        if getattr(normalized, "code", "") == "live_calls_disabled":
                            raise normalized
                        break
                    if normalized.category == "rate_limited" and (normalized.retry_after_seconds or 0) > 60:
                        if candidate_index + 1 < len(candidates):
                            break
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
                            if metrics is not None:
                                metrics.record_retry(workspace_id=workspace_id, session_id=session_id)
                            continue
                    break
            candidate_error = errors[-1] if errors else None
            if candidate_index + 1 < len(candidates) and candidate_error is not None and candidate_error.category in FALLBACK_ERROR_CATEGORIES:
                next_candidate = candidates[candidate_index + 1]
                fallback_history.append(
                    {
                        "from": candidate.model_id,
                        "to": next_candidate.model_id,
                        "reason": candidate_error.category,
                    }
                )
                callback = checkpoint_callback or self.checkpoint_callback
                if callback:
                    callback(next_candidate.model_id, f"provider fallback: {candidate_error.category}")
                logger.warning("Switching approved model from %s to %s", candidate.model_id, next_candidate.model_id)
            elif candidate_index + 1 < len(candidates):
                break

        if bundle_errors:
            raise bundle_errors[-1]

        if self._allow_mock_fallback and self.provider_name != "mock":
            logger.warning("All live model candidates failed; using MockProvider safety fallback")
            mock = MockProvider()
            try:
                response = await mock.complete(
                    ProviderRequest(
                        model_id="mock",
                        messages=request_messages,
                        response_format=response_format,
                        tools=tools,
                        tool_choice=tool_choice,
                        timeout=self.settings.model_timeout,
                        max_tokens=8_192,
                        metadata=request_limits,
                    )
                )
                structured = None
                if response_format and response_format.get("type") == "json_object":
                    try:
                        structured = json.loads(response.content)
                    except json.JSONDecodeError:
                        structured = None
                return ModelResponse(
                    model_used="mock",
                    content=response.content,
                    structured_data=structured,
                    tool_calls=response.tool_calls,
                    usage=response.usage,
                    latency_ms=0,
                    provider_metadata={"provider": "mock"},
                )
            except Exception as exc:
                errors.append(classify_provider_error(exc))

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
        configured = sorted({profile.model_id for profile in self.catalog.profiles.values() if profile.approved and profile.enabled})
        if self.provider_name == "anthropic" and not self.settings.anthropic_live_calls_enabled:
            result = {"status": "disabled", "cause": "live_calls_disabled", "models": {model: None for model in configured}}
            self._health_cache = (now, result)
            return result
        if not self.is_live_provider:
            result = {"status": "ok", "cause": "offline_provider", "models": {model: True for model in configured}}
            self._health_cache = (now, result)
            return result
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
