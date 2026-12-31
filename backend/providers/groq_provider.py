"""LiteLLM-backed Groq provider. No other provider is enabled in Phase 1."""

import asyncio
from collections.abc import Mapping
from typing import Any

from backend.core.exceptions import ModelTimeoutError, ProviderError
from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.core.security import redact_secrets
from .errors import classify_provider_error
from .adapters import openai_message_text

from .base_provider import BaseProvider
from backend.services.tool_protocol import normalize_tool_history


class GroqProvider(BaseProvider):
    name = "groq"

    # Groq's Qwen endpoint rejects the larger catalog default with a 400:
    # ``max_tokens must be less than or equal to 16384``.  Keep this limit at
    # the provider boundary so catalog values remain usable by other providers
    # and every Groq caller gets the same safe request shape.
    _MODEL_MAX_OUTPUT_TOKENS = {
        "qwen/qwen3.8-27b": 16_384,
    }

    def __init__(self, api_key: str | None):
        self.api_key = api_key

    @staticmethod
    def _rate_limit_metadata(response: Any) -> dict[str, Any]:
        """Extract Groq quota headers preserved by LiteLLM, without secrets."""
        candidates = [response]
        for name in ("_response", "response", "raw_response", "http_response"):
            value = getattr(response, name, None)
            if value is not None:
                candidates.append(value)
        headers: Any = None
        for candidate in candidates:
            value = getattr(candidate, "headers", None)
            if value is not None:
                headers = value
                break
        if headers is None and isinstance(response, Mapping):
            headers = response.get("headers")
        if headers is None or not hasattr(headers, "items"):
            return {}
        values = {
            str(key).lower(): str(value)
            for key, value in headers.items()
            if str(key).lower().startswith("x-ratelimit-") or str(key).lower() == "retry-after"
        }
        return {"rate_limits": values} if values else {}

    @classmethod
    def _effective_max_tokens(cls, model_id: str, requested: int | None) -> int | None:
        if requested is None:
            return None
        limit = cls._MODEL_MAX_OUTPUT_TOKENS.get(model_id.lower())
        return min(int(requested), limit) if limit is not None else int(requested)

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        if not self.api_key:
            raise ProviderError("GROQ_API_KEY is not configured", code="missing_api_key", category="auth")
        try:
            from litellm import completion
        except ImportError as exc:
            raise ProviderError("LiteLLM is not installed", code="missing_dependency") from exc

        kwargs: dict[str, Any] = {
            "model": f"groq/{request.model_id}",
            # Groq uses the OpenAI chat-completions protocol: each assistant
            # tool call must be followed by a matching role=tool message before
            # another assistant turn is sent.
            "messages": normalize_tool_history(request.messages),
            "api_key": self.api_key,
            "timeout": request.timeout,
        }
        if request.response_format:
            kwargs["response_format"] = request.response_format
        if request.tools:
            kwargs["tools"] = request.tools
        if request.tool_choice:
            kwargs["tool_choice"] = request.tool_choice
        effective_max_tokens = self._effective_max_tokens(request.model_id, request.max_tokens)
        if effective_max_tokens is not None:
            kwargs["max_tokens"] = effective_max_tokens

        try:
            # LiteLLM's async transport is unreliable under Uvicorn's Windows
            # event loop (it can report "All connection attempts failed" even
            # when the same request succeeds from a normal Python process).
            # Keep the provider async for callers while isolating the blocking
            # OpenAI-compatible request in a worker thread.
            response = await asyncio.wait_for(
                asyncio.to_thread(completion, **kwargs),
                timeout=request.timeout,
            )
        except asyncio.TimeoutError as exc:
            raise ModelTimeoutError(f"Model request exceeded {request.timeout:.1f}s", code="timeout", category="timeout") from exc
        except Exception as exc:
            normalized = classify_provider_error(exc)
            raise ProviderError(
                f"Groq {normalized.category}: {redact_secrets(str(normalized))}",
                code=normalized.category,
                category=normalized.category,
                retry_after_seconds=normalized.retry_after_seconds,
                status_code=normalized.status_code,
                body=normalized.body,
            ) from exc

        choice = response.choices[0]
        message = getattr(choice, "message", None)
        content = openai_message_text(message)
        tool_calls = []
        for call in getattr(message, "tool_calls", None) or []:
            tool_calls.append(call.model_dump() if hasattr(call, "model_dump") else dict(call))
        raw_usage = getattr(response, "usage", None)
        usage = TokenUsage(
            prompt_tokens=getattr(raw_usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(raw_usage, "completion_tokens", 0) or 0,
            total_tokens=getattr(raw_usage, "total_tokens", 0) or 0,
        )
        return ProviderResponse(
            content=content,
            model=request.model_id,
            usage=usage,
            tool_calls=tool_calls,
            raw=response,
            provider_metadata=self._rate_limit_metadata(response),
            stop_reason=str(getattr(choice, "finish_reason", None)) if getattr(choice, "finish_reason", None) else None,
        )

    async def list_models(self) -> list[str]:
        """Validate configured IDs through Groq's OpenAI-compatible models endpoint."""
        if not self.api_key:
            raise ProviderError("GROQ_API_KEY is not configured", code="missing_api_key", category="auth")
        try:
            import httpx

            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(
                    "https://api.groq.com/openai/v1/models",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                response.raise_for_status()
                payload = response.json()
            return [str(item.get("id")) for item in payload.get("data", []) if item.get("id")]
        except Exception as exc:
            raise classify_provider_error(exc) from exc

