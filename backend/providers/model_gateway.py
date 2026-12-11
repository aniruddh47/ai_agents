"""Central model gateway with allowlisting, retries, fallback, and telemetry."""

import asyncio
import json
import logging
from time import perf_counter
from typing import Any

from backend.core.config import ModelCatalog, Settings, get_model_catalog, get_settings
from backend.core.exceptions import ConfigurationError, InvalidModelResponseError, ProviderError
from backend.core.schemas import ModelResponse, ProviderRequest
from backend.core.security import redact_secrets

from .base_provider import BaseProvider
from .groq_provider import GroqProvider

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
        self.provider = provider or GroqProvider(self.settings.groq_api_key)

    def select_profile(self, profile: str | None) -> str:
        if self.settings.model_provider.lower() != "groq":
            raise ConfigurationError("Only the Groq provider is enabled in Phase 1")
        selected = profile or self.settings.default_model_profile
        self.catalog.profile(selected)
        return selected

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
            for attempt in range(self.settings.model_max_retries + 1):
                started = perf_counter()
                try:
                    provider_response = await self.provider.complete(
                        ProviderRequest(
                            model_id=candidate.model_id,
                            messages=messages,
                            response_format=response_format,
                            tools=tools,
                            tool_choice=tool_choice,
                            timeout=self.settings.model_timeout,
                        )
                    )
                    structured = None
                    if response_format and response_format.get("type") == "json_object":
                        try:
                            structured = json.loads(provider_response.content)
                        except json.JSONDecodeError as exc:
                            raise InvalidModelResponseError("Model returned invalid JSON") from exc
                    return ModelResponse(
                        model_used=provider_response.model,
                        content=provider_response.content,
                        structured_data=structured,
                        tool_calls=provider_response.tool_calls,
                        usage=provider_response.usage,
                        latency_ms=(perf_counter() - started) * 1000,
                    )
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
        cause = _cause_code(last)
        reason = _safe_reason(last)
        cause_detail = f"{cause}: {reason}" if reason else cause
        raise ProviderError(
            f"all_approved_models_unavailable (cause: {cause_detail})",
            code="all_approved_models_unavailable",
        ) from last

    @staticmethod
    def _retryable(error: Exception) -> bool:
        return getattr(error, "code", "") in {"rate_limit", "model_timeout", "provider_request_failed"}

