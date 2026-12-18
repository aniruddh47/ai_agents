"""Central model gateway with allowlisting, retries, fallback, and telemetry."""

import asyncio
import json
import logging
import hashlib
import os
from time import perf_counter
from typing import Any

from backend.core.config import ModelCatalog, ModelProfile, Settings, get_model_catalog, get_settings
from backend.core.exceptions import ConfigurationError, InvalidModelResponseError, ProviderError
from backend.core.schemas import ModelResponse, ProviderRequest, TokenUsage
from backend.core.security import redact_secrets
from backend.services.optimization_service import OptimizationService, estimate_tokens

from .base_provider import BaseProvider
from .groq_provider import GroqProvider
from .anthropic_provider import AnthropicProvider
from .mock_provider import MockProvider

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
        self.offline_mode = os.environ.get("MANTIS_OFFLINE_MODE", "").strip() == "1"
        self.provider = provider or (MockProvider() if self.offline_mode else (AnthropicProvider(self.settings.anthropic_api_key, prompt_caching_enabled=self.settings.anthropic_prompt_caching_enabled) if self.settings.model_provider.lower() == "anthropic" else GroqProvider(self.settings.groq_api_key)))
        self.usage_service = None
        self.optimization_service = None
        self._response_cache: dict[str, tuple[float, ModelResponse]] = {}

    def select_profile(self, profile: str | None) -> str:
        selected = profile or self.settings.default_model_profile
        if self.settings.model_provider.lower() == "anthropic" and not self._injected_provider:
            if selected in {"general", "planning", "claude-simple"}:
                selected = "claude-simple"
            elif selected in {"coding", "reasoning", "claude-complex"}:
                selected = "claude-complex"
        selected_profile = self.catalog.profile(selected)
        if not self.offline_mode and selected_profile.provider.lower() != self.settings.model_provider.lower():
            raise ConfigurationError(f"Profile provider {selected_profile.provider} does not match configured provider {self.settings.model_provider}")
        return selected

    @property
    def provider_name(self) -> str:
        return "mock" if isinstance(self.provider, MockProvider) else self.settings.model_provider.lower()

    @property
    def is_live_provider(self) -> bool:
        return not self.offline_mode and not isinstance(self.provider, MockProvider)

    def route_profile(self, task: str, requested_profile: str | None = None) -> str:
        """Keep explicit selections; cheaply route Auto requests by task shape."""
        if requested_profile and requested_profile != "auto":
            if self.settings.model_provider.lower() == "anthropic" and not self._injected_provider:
                aliases = {
                    "general": "claude-simple", "planning": "claude-simple", "claude-simple": "claude-simple",
                    "coding": "claude-complex", "reasoning": "claude-complex", "claude-complex": "claude-complex",
                }
                if requested_profile in aliases:
                    selected = aliases[requested_profile]
                    self.select_profile(selected)
                    return selected
                self.select_profile(requested_profile)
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
        optimization_context: dict[str, Any] | None = None,
    ) -> ModelResponse:
        task_text = str((optimization_context or {}).get("task", ""))
        if profile in {None, "auto"} and task_text:
            profile = self.route_profile(task_text, profile)
        selected_profile = self.select_profile(profile)
        primary = self.catalog.profile(selected_profile)
        if self.settings.model_provider.lower() == "anthropic" and not self._injected_provider:
            model_id = self.settings.anthropic_complex_model if selected_profile == "claude-complex" else self.settings.anthropic_simple_model
            primary = primary.model_copy(update={"model_id": model_id})
        optimization_metrics: dict[str, Any] = {}
        if self.optimization_service:
            messages, optimization_metrics = self.optimization_service.prepare(
                messages,
                task=str((optimization_context or {}).get("task", "")),
                workspace_id=(optimization_context or {}).get("workspace_id"),
                user_key=(optimization_context or {}).get("user_key"),
                request_key=(optimization_context or {}).get("request_key"),
                model_profile=primary,
                tools=tools,
            )
        diagnostic_conversation = str((optimization_context or {}).get("conversation_id") or "")
        max_tokens = self._max_tokens(selected_profile) if primary.provider.lower() == "anthropic" else 2048
        if self.optimization_service:
            safe_cache_key = self.optimization_service.response_cache_key(
                messages, profile=selected_profile, model_id=primary.model_id,
                workspace_id=(optimization_context or {}).get("workspace_id"),
                user_key=(optimization_context or {}).get("user_key"), has_tools=bool(tools),
                response_format=response_format, tool_choice=tool_choice, max_tokens=max_tokens,
            )
        else:
            safe_cache_key = self._safe_response_key(
                messages, selected_profile, primary.model_id,
                user_key=(optimization_context or {}).get("user_key"),
                workspace_id=(optimization_context or {}).get("workspace_id"),
                response_format=response_format, tool_choice=tool_choice,
                max_tokens=max_tokens, has_tools=bool(tools),
            )
        if safe_cache_key:
            safe_cache_key = OptimizationService.scope_cache_key(
                safe_cache_key, workspace_id=(optimization_context or {}).get("workspace_id"),
                user_key=(optimization_context or {}).get("user_key"),
            )
        # Anthropic diagnostics require an actual request on every conversation
        # turn so each successful response can establish the next fingerprint.
        if diagnostic_conversation:
            safe_cache_key = None
        if safe_cache_key:
            cached = self._cached_response(safe_cache_key)
            if cached is None and self.optimization_service:
                persisted = self.optimization_service.get_response(safe_cache_key)
                if persisted:
                    cached = ModelResponse(model_used=persisted["model"], content=persisted["content"], usage=TokenUsage(), latency_ms=0)
                    self._response_cache[safe_cache_key] = (asyncio.get_running_loop().time() + 300, cached)
            if cached:
                cached = cached.model_copy(update={"usage": TokenUsage(), "latency_ms": 0})
                if self.usage_service:
                    self.usage_service.record(primary.model_id, input_tokens=0, output_tokens=0, api_call=False, cache_hit=True)
                if self.optimization_service:
                    self.optimization_service.record(optimization_metrics, model=cached.model_used, usage=cached.usage, api_call=False, response_cache_hit=True)
                return cached
        optimization_metrics = await self._refine_token_estimate(messages, tools, primary, max_tokens, optimization_metrics)
        self._check_budget(primary, messages, max_tokens, tools, optimization_metrics.get("estimated_input_tokens"))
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
        attempts_made = 0
        for candidate in candidates:
            if errors and getattr(errors[-1], "code", "") == "request_too_large":
                break
            for attempt in range(self.settings.model_max_retries + 1):
                attempts_made += 1
                started = perf_counter()
                try:
                    candidate_provider = self._provider_for(candidate)
                    if candidate.provider.lower() == "anthropic" and not self._injected_provider:
                        candidate = candidate.model_copy(update={"model_id": self.settings.anthropic_complex_model if selected_profile == "claude-complex" else self.settings.anthropic_simple_model})
                    diagnostics_enabled = bool(
                        diagnostic_conversation and candidate.provider.lower() == "anthropic"
                        and (optimization_context or {}).get("user_key")
                        and isinstance(candidate_provider, AnthropicProvider) and self.optimization_service
                    )
                    previous_response_id = None
                    if diagnostics_enabled:
                        try:
                            previous_response_id = self.optimization_service.previous_claude_response_id(
                                user_key=(optimization_context or {}).get("user_key"),
                                workspace_id=(optimization_context or {}).get("workspace_id"),
                                conversation_id=diagnostic_conversation,
                            )
                        except Exception as diagnostic_error:
                            logger.warning("Claude diagnostic lookup unavailable exception_type=%s", type(diagnostic_error).__name__)
                    provider_response = await candidate_provider.complete(
                        ProviderRequest(
                            model_id=candidate.model_id,
                            messages=messages if candidate.provider.lower() == "anthropic" else [{key: value for key, value in message.items() if key != "_cache_prefix"} for message in messages],
                            response_format=response_format,
                            tools=tools,
                            tool_choice=tool_choice,
                            timeout=self.settings.model_timeout,
                            max_tokens=max_tokens if candidate.provider.lower() == "anthropic" else 2048,
                            diagnostics_enabled=diagnostics_enabled,
                            diagnostics_previous_message_id=previous_response_id,
                        )
                    )
                    if diagnostics_enabled and provider_response.message_id:
                        try:
                            self.optimization_service.record_claude_diagnostics(
                                user_key=(optimization_context or {}).get("user_key"),
                                workspace_id=(optimization_context or {}).get("workspace_id"),
                                conversation_id=diagnostic_conversation, model=provider_response.model,
                                response_id=provider_response.message_id,
                                previous_response_id=previous_response_id,
                                diagnostics=provider_response.diagnostics, usage=provider_response.usage,
                            )
                        except Exception as diagnostic_error:
                            logger.warning("Claude diagnostic persistence unavailable exception_type=%s", type(diagnostic_error).__name__)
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
                        if self.optimization_service:
                            self.optimization_service.put_response(safe_cache_key, content=result.content, model=result.model_used, usage=result.usage)
                    if self.optimization_service:
                        try:
                            self.optimization_service.record(
                                optimization_metrics, model=result.model_used, usage=result.usage,
                                retries=max(0, attempts_made - 1), api_call=True,
                                validation_status="valid_json" if structured is not None else "not_run",
                            )
                        except Exception as telemetry_error:
                            logger.warning("Optimization telemetry persistence unavailable exception_type=%s", type(telemetry_error).__name__)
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
        if self.optimization_service:
            self.optimization_service.record(optimization_metrics, model=primary.model_id,
                                             retries=max(0, attempts_made - 1), api_call=attempts_made > 0,
                                             validation_status="provider_error")
        if getattr(last, "code", "") == "request_too_large":
            raise last
        cause = _cause_code(last)
        reason = _safe_reason(last)
        cause_detail = f"{cause}: {reason}" if reason else cause
        raise ProviderError(
            f"all_approved_models_unavailable (cause: {cause_detail})",
            code="all_approved_models_unavailable",
        ) from last

    async def stream(self, messages: list[dict[str, Any]], *, profile: str | None = None,
                     optimization_context: dict[str, Any] | None = None):
        """Yield response text from the selected approved provider model."""
        task_text = str((optimization_context or {}).get("task", ""))
        if profile in {None, "auto"} and task_text:
            profile = self.route_profile(task_text, profile)
        selected_profile = self.select_profile(profile)
        candidate = self.catalog.profile(selected_profile)
        if self.settings.model_provider.lower() == "anthropic" and not self._injected_provider:
            candidate = candidate.model_copy(update={"model_id": self.settings.anthropic_complex_model if selected_profile == "claude-complex" else self.settings.anthropic_simple_model})
        optimization_metrics: dict[str, Any] = {}
        if self.optimization_service:
            messages, optimization_metrics = self.optimization_service.prepare(
                messages, task=str((optimization_context or {}).get("task", "")),
                workspace_id=(optimization_context or {}).get("workspace_id"),
                user_key=(optimization_context or {}).get("user_key"),
                request_key=(optimization_context or {}).get("request_key"), model_profile=candidate,
            )
        diagnostic_conversation = str((optimization_context or {}).get("conversation_id") or "")
        provider = self._provider_for(candidate)
        max_tokens = self._max_tokens(selected_profile) if candidate.provider.lower() == "anthropic" else 2048
        if self.optimization_service:
            cache_key = self.optimization_service.response_cache_key(
                messages, profile=selected_profile, model_id=candidate.model_id,
                workspace_id=(optimization_context or {}).get("workspace_id"),
                user_key=(optimization_context or {}).get("user_key"), max_tokens=max_tokens,
            )
        else:
            cache_key = self._safe_response_key(
                messages, selected_profile, candidate.model_id,
                user_key=(optimization_context or {}).get("user_key"),
                workspace_id=(optimization_context or {}).get("workspace_id"),
                max_tokens=max_tokens,
            )
        if cache_key:
            cache_key = OptimizationService.scope_cache_key(
                cache_key, workspace_id=(optimization_context or {}).get("workspace_id"),
                user_key=(optimization_context or {}).get("user_key"),
            )
        if diagnostic_conversation:
            cache_key = None
        if cache_key:
            cached = self._cached_response(cache_key)
            if cached is None and self.optimization_service:
                persisted = self.optimization_service.get_response(cache_key)
                if persisted:
                    cached = ModelResponse(model_used=persisted["model"], content=persisted["content"], usage=TokenUsage(), latency_ms=0)
                    self._response_cache[cache_key] = (asyncio.get_running_loop().time() + 300, cached)
            if cached:
                cached = cached.model_copy(update={"usage": TokenUsage(), "latency_ms": 0})
                if self.usage_service:
                    self.usage_service.record(candidate.model_id, input_tokens=0, output_tokens=0, api_call=False, cache_hit=True)
                if self.optimization_service:
                    self.optimization_service.record(optimization_metrics, model=cached.model_used, usage=cached.usage, api_call=False, response_cache_hit=True)
                if cached.content:
                    yield cached.content
                return
        optimization_metrics = await self._refine_token_estimate(messages, None, candidate, max_tokens, optimization_metrics)
        self._check_budget(candidate, messages, max_tokens, estimated_input_tokens=optimization_metrics.get("estimated_input_tokens"))
        request_messages = messages if candidate.provider.lower() == "anthropic" else [{key: value for key, value in message.items() if key != "_cache_prefix"} for message in messages]
        diagnostics_enabled = bool(diagnostic_conversation and (optimization_context or {}).get("user_key") and candidate.provider.lower() == "anthropic" and isinstance(provider, AnthropicProvider) and self.optimization_service)
        previous_response_id = None
        if diagnostics_enabled:
            try:
                previous_response_id = self.optimization_service.previous_claude_response_id(
                    user_key=(optimization_context or {}).get("user_key"),
                    workspace_id=(optimization_context or {}).get("workspace_id"), conversation_id=diagnostic_conversation,
                )
            except Exception as diagnostic_error:
                logger.warning("Claude diagnostic lookup unavailable exception_type=%s", type(diagnostic_error).__name__)
        request = ProviderRequest(model_id=candidate.model_id, messages=request_messages, timeout=self.settings.model_timeout, max_tokens=max_tokens,
                                 diagnostics_enabled=diagnostics_enabled, diagnostics_previous_message_id=previous_response_id)
        collected = []
        async for part in provider.stream(request):
            collected.append(part)
            yield part
        if cache_key:
            response = ModelResponse(model_used=candidate.model_id, content="".join(collected), latency_ms=0)
            self._response_cache[cache_key] = (asyncio.get_running_loop().time() + 300, response)
            if self.optimization_service:
                self.optimization_service.put_response(cache_key, content=response.content, model=response.model_used, usage=response.usage)
        if candidate.provider.lower() == "anthropic" and self.usage_service:
            usage = getattr(provider, "last_stream_usage", None)
            if usage:
                self.usage_service.record(candidate.model_id, input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens, cache_creation_tokens=usage.cache_creation_tokens, cache_read_tokens=usage.cache_read_tokens)
        if diagnostics_enabled and getattr(provider, "last_stream_message_id", None):
            try:
                self.optimization_service.record_claude_diagnostics(
                    user_key=(optimization_context or {}).get("user_key"),
                    workspace_id=(optimization_context or {}).get("workspace_id"),
                    conversation_id=diagnostic_conversation, model=candidate.model_id,
                    response_id=provider.last_stream_message_id, previous_response_id=previous_response_id,
                    diagnostics=getattr(provider, "last_stream_diagnostics", None), usage=getattr(provider, "last_stream_usage", None),
                )
            except Exception as diagnostic_error:
                logger.warning("Claude diagnostic persistence unavailable exception_type=%s", type(diagnostic_error).__name__)
        if self.optimization_service:
            usage = getattr(provider, "last_stream_usage", None)
            try:
                self.optimization_service.record(optimization_metrics, model=candidate.model_id, usage=usage)
            except Exception as telemetry_error:
                logger.warning("Optimization telemetry persistence unavailable exception_type=%s", type(telemetry_error).__name__)

    def _provider_for(self, profile):
        # Keep one configured provider client and its connection pool for the app lifetime.
        if profile.provider.lower() != self.settings.model_provider.lower() and not self._injected_provider:
            raise ConfigurationError(f"Profile provider {profile.provider} does not match configured provider {self.settings.model_provider}")
        return self.provider

    async def _refine_token_estimate(self, messages, tools, profile, max_tokens, metrics):
        counter = getattr(self.provider, "count_tokens", None)
        if profile.provider.lower() != "anthropic" or not callable(counter):
            return metrics
        estimated = int(metrics.get("estimated_input_tokens", 0))
        budget = int(metrics.get("budget_tokens", 0))
        if not budget or estimated < int(budget * 0.8):
            return metrics
        try:
            exact = await counter(ProviderRequest(
                model_id=profile.model_id, messages=messages, tools=tools,
                timeout=min(self.settings.model_timeout, 10.0), max_tokens=max_tokens,
            ))
        except Exception:
            exact = None
        if exact is not None:
            metrics["estimated_input_tokens"] = int(exact)
            metrics["token_count_api_calls"] = 1
        return metrics

    def _cached_response(self, key: str):
        now = asyncio.get_running_loop().time()
        for expired in [item for item, (expires, _) in self._response_cache.items() if expires <= now]:
            self._response_cache.pop(expired, None)
        cached = self._response_cache.get(key)
        return cached[1] if cached else None

    def _max_tokens(self, profile_name: str) -> int:
        return min(2048, self.settings.anthropic_max_tokens) if profile_name == "claude-simple" else self.settings.anthropic_max_tokens

    def _check_budget(self, profile, messages, max_tokens: int, tools=None, estimated_input_tokens: int | None = None):
        context_capacity = int(getattr(profile, "context_capacity", 128_000))
        estimated_input = max(1, int(estimated_input_tokens)) if estimated_input_tokens is not None else estimate_tokens(messages, tools)
        if estimated_input + max_tokens + 1_000 > context_capacity:
            raise ProviderError("Request exceeds the configured model context budget", code="request_too_large")
        if profile.provider.lower() != "anthropic" or not self.usage_service:
            return
        summary = self.usage_service.summary()
        budget = summary["budget"]
        if summary["daily_limit_reached"] or summary["monthly_limit_reached"]:
            raise ProviderError("Claude API spending limit reached", code="spending_limit_reached")
        rates = self.usage_service.pricing.get(profile.model_id, {})
        estimated_cost = (estimated_input * rates.get("input", 0) + max_tokens * rates.get("output", 0)) / 1_000_000
        if budget["daily_limit"] and summary["today"]["cost_usd"] + estimated_cost > budget["daily_limit"]:
            raise ProviderError("Claude API daily spending limit would be exceeded", code="spending_limit_reached")
        if budget["monthly_limit"] and summary["month"]["cost_usd"] + estimated_cost > budget["monthly_limit"]:
            raise ProviderError("Claude API monthly spending limit would be exceeded", code="spending_limit_reached")

    @staticmethod
    def _safe_response_key(messages, profile, model_id, *, user_key=None, workspace_id=None,
                           response_format=None, tool_choice=None, max_tokens=None, has_tools=False):
        if not user_key or has_tools or len(messages) != 1 or messages[0].get("role") != "user":
            return None
        text = str(messages[0].get("content", "")).strip()
        if len(text) > 500 or any(term in text.casefold() for term in ("my ", "this ", "current", "project", "file", "code", "debug", "implement", "fix", "change", "create", "latest", "context", "version", "mantis", "workspace", "repository", "github", "claude")):
            return None
        if not any(text.casefold().startswith(prefix) for prefix in ("what is ", "define ", "explain ")):
            return None
        material = json.dumps({
            "version": 2, "profile": profile, "model": model_id, "text": text.casefold(),
            "response_format": response_format, "tool_choice": tool_choice,
            "max_tokens": max_tokens, "workspace_id": workspace_id,
        }, sort_keys=True, separators=(",", ":"), default=str)
        digest = hashlib.sha256(material.encode()).hexdigest()
        return digest

    @staticmethod
    def _retryable(error: Exception) -> bool:
        return getattr(error, "code", "") in {"model_timeout", "provider_request_failed"}

