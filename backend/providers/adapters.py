"""Provider-neutral LLM adapter contracts.

The gateway still accepts the legacy ``BaseProvider`` interface. These
adapters make provider selection explicit and keep SDK-specific response
parsing out of agent code.
"""

from __future__ import annotations

import asyncio
import json
import os
from abc import ABC, abstractmethod
from typing import Any

from backend.core.exceptions import ProviderError
from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.core.security import redact_secrets

from .errors import classify_provider_error
from .mock_provider import MockProvider


class NormalizedResponse:
    def __init__(
        self,
        text: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        usage: TokenUsage | None = None,
        finish_reason: str | None = None,
        error: ProviderError | None = None,
    ) -> None:
        self.text = text
        self.tool_calls = tool_calls or []
        self.usage = usage or TokenUsage()
        self.finish_reason = finish_reason
        self.error = error

    def model_dump(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "tool_calls": self.tool_calls,
            "usage": self.usage.model_dump(),
            "finish_reason": self.finish_reason,
            "error": str(self.error) if self.error else None,
        }


def _text_from_content(value: Any) -> str:
    """Normalize OpenAI-compatible text content without exposing raw SDK objects."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text") or item.get("content")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    if isinstance(value, dict):
        text = value.get("text") or value.get("content")
        return text if isinstance(text, str) else ""
    return ""


def openai_message_text(message: Any) -> str:
    """Extract only provider content intended for the user-facing answer.

    Reasoning fields are deliberately excluded. They are internal/provider
    reasoning, not a documented final-answer channel, and must never be
    surfaced as the assistant's response.
    """
    content = _text_from_content(getattr(message, "content", None))
    return content if content.strip() else ""


class LLMAdapter(ABC):
    name = "unknown"

    @abstractmethod
    async def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        limits: dict[str, Any] | None = None,
    ) -> NormalizedResponse:
        """Generate one normalized response."""

    async def list_models(self) -> list[str] | None:
        return None


def _normalized_response(response: Any) -> NormalizedResponse:
    choice = response.choices[0]
    message = getattr(choice, "message", None)
    calls: list[dict[str, Any]] = []
    for call in getattr(message, "tool_calls", None) or []:
        if hasattr(call, "model_dump"):
            calls.append(call.model_dump())
        elif isinstance(call, dict):
            calls.append(call)
        else:
            calls.append(dict(call))
    raw_usage = getattr(response, "usage", None)
    usage = TokenUsage(
        prompt_tokens=getattr(raw_usage, "prompt_tokens", 0) or 0,
        completion_tokens=getattr(raw_usage, "completion_tokens", 0) or 0,
        total_tokens=getattr(raw_usage, "total_tokens", 0) or 0,
    )
    return NormalizedResponse(
        text=openai_message_text(message),
        tool_calls=calls,
        usage=usage,
        finish_reason=getattr(choice, "finish_reason", None),
    )


class OpenAICompatibleAdapter(LLMAdapter):
    """LiteLLM adapter for an OpenAI-compatible chat-completions endpoint."""

    name = "openai_compatible"

    def __init__(self, *, base_url: str, api_key_env: str, model_id: str | None = None, provider_name: str | None = None):
        self.base_url = base_url
        self.api_key_env = api_key_env
        self.model_id = model_id
        self.name = provider_name or self.name

    async def generate(self, messages, tools=None, limits=None) -> NormalizedResponse:
        limits = limits or {}
        api_key = os.environ.get(self.api_key_env)
        if not api_key:
            return NormalizedResponse(error=ProviderError(f"{self.api_key_env} is not configured", code="auth", category="auth"))
        try:
            from litellm import acompletion
            kwargs: dict[str, Any] = {
                "model": str(limits.get("model_id") or self.model_id or ""),
                "messages": messages,
                "api_key": api_key,
                "api_base": self.base_url,
                "timeout": float(limits.get("timeout", 60)),
            }
            if limits.get("max_tokens") is not None:
                kwargs["max_tokens"] = int(limits["max_tokens"])
            if limits.get("response_format"):
                kwargs["response_format"] = limits["response_format"]
            if tools:
                kwargs["tools"] = tools
            if limits.get("tool_choice") is not None:
                kwargs["tool_choice"] = limits["tool_choice"]
            response = await asyncio.wait_for(acompletion(**kwargs), timeout=kwargs["timeout"])
            return _normalized_response(response)
        except Exception as exc:
            return NormalizedResponse(error=classify_provider_error(exc))

    async def list_models(self) -> list[str] | None:
        # LiteLLM does not expose a provider-neutral models-list API. A
        # configured adapter can still be health-checked by an application
        # supplied callback without exposing credentials here.
        return None


class GroqAdapter(OpenAICompatibleAdapter):
    name = "groq"

    def __init__(self, *, api_key_env: str = "GROQ_API_KEY", model_id: str | None = None):
        super().__init__(
            base_url="https://api.groq.com/openai/v1",
            api_key_env=api_key_env,
            model_id=model_id,
            provider_name="groq",
        )


class MockAdapter(LLMAdapter):
    name = "mock"

    def __init__(self, provider: MockProvider | None = None):
        self.provider = provider or MockProvider()

    async def generate(self, messages, tools=None, limits=None) -> NormalizedResponse:
        limits = limits or {}
        try:
            response = await self.provider.complete(
                ProviderRequest(
                    model_id=str(limits.get("model_id", "mock")),
                    messages=messages,
                    tools=tools,
                    tool_choice=limits.get("tool_choice"),
                    response_format=limits.get("response_format"),
                    timeout=float(limits.get("timeout", 60)),
                )
            )
            return NormalizedResponse(
                text=response.content,
                tool_calls=response.tool_calls,
                usage=response.usage,
            )
        except Exception as exc:
            return NormalizedResponse(error=classify_provider_error(exc))


def provider_response(response: NormalizedResponse, model_id: str) -> ProviderResponse:
    if response.error:
        raise response.error
    return ProviderResponse(
        content=response.text,
        model=model_id,
        usage=response.usage,
        tool_calls=response.tool_calls,
    )
