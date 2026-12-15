"""LiteLLM-backed Groq provider. No other provider is enabled in Phase 1."""

import asyncio
from collections.abc import AsyncIterator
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
            if "input tokens per m" in message or "request too large" in message:
                raise ProviderError("This request exceeded the model's input-token limit. Mantis reduced workspace context; try again with fewer attached files.", code="request_too_large") from exc
            if "ratelimiterror" in message or "rate limit" in message or "429" in message:
                raise RateLimitError("Groq is temporarily rate-limited. Wait about a minute, then retry.") from exc
            if "401" in message or "403" in message or "authentication" in message or "invalid api key" in message:
                raise ProviderError("Groq authentication failed", code="invalid_api_key") from exc
            reason = " ".join(redact_secrets(str(exc)).split())[:240]
            if "404" in message or "model not found" in message or "does not exist" in message:
                raise ProviderError(f"Groq model not found: {reason}", code="model_not_found") from exc
            if "400" in message or "bad request" in message or "badrequesterror" in message or "tool call validation failed" in message or "invalid request" in message:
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

    async def stream(self, request: ProviderRequest) -> AsyncIterator[str]:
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
            "stream": True,
        }
        try:
            response = await asyncio.wait_for(acompletion(**kwargs), timeout=request.timeout)
            iterator = response.__aiter__()
            deadline = asyncio.get_running_loop().time() + request.timeout
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                try:
                    chunk = await asyncio.wait_for(iterator.__anext__(), timeout=remaining)
                except StopAsyncIteration:
                    break
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                content = getattr(delta, "content", None)
                if isinstance(content, str) and content:
                    yield content
        except asyncio.TimeoutError as exc:
            raise ModelTimeoutError(f"Model request exceeded {request.timeout:.1f}s") from exc
        except (ProviderError, ModelTimeoutError):
            raise
        except Exception as exc:
            message = str(exc).lower()
            if "input tokens per m" in message or "request too large" in message:
                raise ProviderError("This request exceeded the model's input-token limit. Mantis reduced workspace context; try again with fewer attached files.", code="request_too_large") from exc
            if "ratelimiterror" in message or "rate limit" in message or "429" in message:
                raise RateLimitError("Groq is temporarily rate-limited. Wait about a minute, then retry.") from exc
            if "401" in message or "403" in message or "authentication" in message or "invalid api key" in message:
                raise ProviderError("Groq authentication failed", code="invalid_api_key") from exc
            reason = " ".join(redact_secrets(str(exc)).split())[:240]
            if "400" in message or "bad request" in message or "badrequesterror" in message or "tool call validation failed" in message or "invalid request" in message:
                raise ProviderError(f"Groq streaming request was rejected: {reason}", code="bad_request") from exc
            raise ProviderError(f"Groq streaming request failed: {reason}", code="provider_request_failed") from exc

