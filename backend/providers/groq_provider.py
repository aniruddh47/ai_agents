"""LiteLLM-backed Groq provider. No other provider is enabled in Phase 1."""

import asyncio
from typing import Any

from backend.core.exceptions import ModelTimeoutError, ProviderError, RateLimitError
from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.core.security import redact_secrets

from .base_provider import BaseProvider


class GroqProvider(BaseProvider):
    def __init__(self, api_key: str | None):
        self.api_key = api_key

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        if not self.api_key:
            raise ProviderError("GROQ_API_KEY is not configured", code="missing_api_key")
        try:
            from litellm import acompletion
        except ImportError as exc:
            raise ProviderError("LiteLLM is not installed", code="missing_dependency") from exc

        kwargs: dict[str, Any] = {
            "model": f"groq/{request.model_id}",
            "messages": request.messages,
            "api_key": self.api_key,
            "timeout": request.timeout,
        }
        if request.response_format:
            kwargs["response_format"] = request.response_format
        if request.tools:
            kwargs["tools"] = request.tools
        if request.tool_choice:
            kwargs["tool_choice"] = request.tool_choice

        try:
            response = await asyncio.wait_for(acompletion(**kwargs), timeout=request.timeout)
        except asyncio.TimeoutError as exc:
            raise ModelTimeoutError(f"Model request exceeded {request.timeout:.1f}s") from exc
        except Exception as exc:
            message = str(exc).lower()
            if "rate limit" in message or "429" in message:
                raise RateLimitError("Groq rate limit reached") from exc
            if "401" in message or "403" in message or "authentication" in message or "invalid api key" in message:
                raise ProviderError("Groq authentication failed", code="invalid_api_key") from exc
            reason = " ".join(redact_secrets(str(exc)).split())[:240]
            if "404" in message or "model not found" in message or "does not exist" in message:
                raise ProviderError(f"Groq model not found: {reason}", code="model_not_found") from exc
            if "400" in message or "bad request" in message or "invalid request" in message:
                raise ProviderError(f"Groq request rejected: {reason}", code="bad_request") from exc
            raise ProviderError(f"Groq request failed: {reason}", code="provider_request_failed") from exc

        choice = response.choices[0]
        message = getattr(choice, "message", None)
        content = getattr(message, "content", "") or ""
        tool_calls = []
        for call in getattr(message, "tool_calls", None) or []:
            tool_calls.append(call.model_dump() if hasattr(call, "model_dump") else dict(call))
        raw_usage = getattr(response, "usage", None)
        usage = TokenUsage(
            prompt_tokens=getattr(raw_usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(raw_usage, "completion_tokens", 0) or 0,
            total_tokens=getattr(raw_usage, "total_tokens", 0) or 0,
        )
        return ProviderResponse(content=content, model=request.model_id, usage=usage, tool_calls=tool_calls, raw=response)

