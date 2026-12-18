"""Anthropic Messages API adapter implementing the shared provider contract."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from backend.core.exceptions import ModelTimeoutError, ProviderError, RateLimitError
from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.core.security import redact_secrets
from .base_provider import BaseProvider

_MISSING = object()


class AnthropicProvider(BaseProvider):
    def __init__(self, api_key: str | None, *, prompt_caching_enabled: bool = True):
        self.api_key = api_key
        self.prompt_caching_enabled = prompt_caching_enabled
        self._client = None
        self.last_stream_usage = TokenUsage()
        self.last_stream_message_id: str | None = None
        self.last_stream_diagnostics: dict[str, Any] | None = None

    @staticmethod
    def _plain(value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, dict):
            return {str(key): AnthropicProvider._plain(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [AnthropicProvider._plain(item) for item in value]
        if hasattr(value, "model_dump"):
            return AnthropicProvider._plain(value.model_dump(mode="json", exclude_none=False))
        if hasattr(value, "__dict__"):
            return AnthropicProvider._plain(vars(value))
        return value

    @classmethod
    def _diagnostics_data(cls, value: Any) -> dict[str, Any] | None:
        if value is _MISSING:
            return None
        if value is None:
            # The documented API response uses null for first turn or no
            # divergence; an absent field is handled separately as unavailable.
            return {}
        data = cls._plain(value)
        if not isinstance(data, dict):
            return None
        if "cache_miss_reason" not in data:
            return None
        reason = data.get("cache_miss_reason")
        if reason is None:
            return {"cache_miss_reason": None}
        if not isinstance(reason, dict):
            return None
        kind = reason.get("type")
        if not isinstance(kind, str):
            return None
        result = {"cache_miss_reason": {"type": kind}}
        missed = reason.get("cache_missed_input_tokens")
        if isinstance(missed, int) and missed >= 0:
            result["cache_miss_reason"]["cache_missed_input_tokens"] = missed
        return result

    @classmethod
    def _response_diagnostics(cls, response: Any) -> dict[str, Any] | None:
        """Use SDK field-set metadata to distinguish API null from omission."""
        if isinstance(response, dict):
            return cls._diagnostics_data(response.get("diagnostics", _MISSING))
        fields_set = getattr(response, "model_fields_set", None)
        if fields_set is None:
            fields_set = getattr(response, "__fields_set__", None)
        if fields_set is not None and "diagnostics" not in fields_set:
            return None
        return cls._diagnostics_data(getattr(response, "diagnostics", _MISSING))

    @staticmethod
    def _cache_min_chars(model_id: str) -> int:
        model = model_id.lower()
        if any(name in model for name in ("haiku-4-5", "opus-4-6", "opus-4-5")):
            return 16_384
        if any(name in model for name in ("opus-4-7", "mythos-preview")):
            return 8_192
        if any(name in model for name in ("5-5", "fable", "mythos")):
            return 2_048
        return 4_096

    def _get_client(self):
        if not self.api_key:
            raise ProviderError("ANTHROPIC_API_KEY is not configured", code="missing_api_key")
        if self._client is None:
            try:
                from anthropic import AsyncAnthropic
            except ImportError as exc:
                raise ProviderError("Anthropic SDK is not installed", code="missing_dependency") from exc
            self._client = AsyncAnthropic(api_key=self.api_key)
        return self._client

    @staticmethod
    def _request_parts(request: ProviderRequest, *, prompt_caching_enabled: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]] | None]:
        system_text = "\n\n".join(str(message.get("content", "")) for message in request.messages if message.get("role") == "system").strip()
        if request.response_format and request.response_format.get("type") == "json_object":
            system_text = (system_text + "\nReturn only one valid JSON object. Do not include markdown fences or surrounding text.").strip()
        messages: list[dict[str, Any]] = []
        for original in request.messages:
            if original.get("role") == "system":
                continue
            message = dict(original)
            requested_cache_prefix = bool(message.pop("_cache_prefix", False))
            is_cache_prefix = prompt_caching_enabled and requested_cache_prefix
            role = message.get("role")
            if role == "tool":
                result_block = {"type": "tool_result", "tool_use_id": message.get("tool_call_id", ""), "content": str(message.get("content", ""))}
                if messages and messages[-1].get("role") == "user" and isinstance(messages[-1].get("content"), list):
                    messages[-1]["content"].append(result_block)
                else:
                    messages.append({"role": "user", "content": [result_block]})
                continue
            if role not in {"user", "assistant"}:
                continue
            content: Any = message.get("content", "") or ""
            if role == "assistant" and message.get("tool_calls"):
                blocks = ([{"type": "text", "text": content}] if content else [])
                for call in message["tool_calls"]:
                    function = call.get("function", {})
                    arguments = function.get("arguments", {})
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments or "{}")
                        except json.JSONDecodeError:
                            arguments = {}
                    blocks.append({"type": "tool_use", "id": call.get("id", "tool-use"), "name": function.get("name", "tool"), "input": arguments if isinstance(arguments, dict) else {}})
                content = blocks
            if is_cache_prefix and isinstance(content, str):
                min_chars = AnthropicProvider._cache_min_chars(request.model_id)
                if len(content) >= min_chars:
                    content = [{"type": "text", "text": content, "cache_control": {"type": "ephemeral", "ttl": "5m"}}]
            messages.append({"role": role, "content": content})
        system: list[dict[str, Any]] = []
        if system_text:
            block: dict[str, Any] = {"type": "text", "text": system_text}
            # Explicit caching is only worthwhile above Anthropic's minimum cacheable prefix.
            min_chars = AnthropicProvider._cache_min_chars(request.model_id)
            if prompt_caching_enabled and len(system_text) >= min_chars:
                block["cache_control"] = {"type": "ephemeral", "ttl": "5m"}
            system.append(block)
        tools = None
        if request.tools:
            tools = []
            for item in request.tools:
                function = item.get("function", item)
                tools.append({"name": function.get("name", "tool"), "description": function.get("description", ""), "input_schema": function.get("parameters", function.get("input_schema", {"type": "object", "properties": {}}))})
            min_chars = AnthropicProvider._cache_min_chars(request.model_id)
            if prompt_caching_enabled and len(json.dumps(tools, ensure_ascii=False)) >= min_chars:
                tools[-1]["cache_control"] = {"type": "ephemeral", "ttl": "5m"}
        return system, messages, tools

    @staticmethod
    def _map_response(response: Any, model_id: str) -> ProviderResponse:
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for block in getattr(response, "content", []) or []:
            if getattr(block, "type", "") == "text":
                text_parts.append(getattr(block, "text", ""))
            elif getattr(block, "type", "") == "tool_use":
                tool_calls.append({"id": block.id, "type": "function", "function": {"name": block.name, "arguments": block.input}})
        raw = getattr(response, "usage", None)
        cache_creation = getattr(raw, "cache_creation_input_tokens", 0) or 0
        cache_read = getattr(raw, "cache_read_input_tokens", 0) or 0
        input_tokens = getattr(raw, "input_tokens", 0) or 0
        output_tokens = getattr(raw, "output_tokens", 0) or 0
        usage = TokenUsage(prompt_tokens=input_tokens, completion_tokens=output_tokens, total_tokens=input_tokens + output_tokens + cache_creation + cache_read, cache_creation_tokens=cache_creation, cache_read_tokens=cache_read)
        return ProviderResponse(content="\n".join(text_parts), model=getattr(response, "model", model_id), usage=usage, tool_calls=tool_calls, raw=response,
                                message_id=getattr(response, "id", None), diagnostics=AnthropicProvider._response_diagnostics(response))

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        system, messages, tools = self._request_parts(request, prompt_caching_enabled=self.prompt_caching_enabled)
        kwargs: dict[str, Any] = {"model": request.model_id, "max_tokens": request.max_tokens, "messages": messages}
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        kwargs["timeout"] = request.timeout
        if request.tool_choice:
            choice = request.tool_choice
            kwargs["tool_choice"] = {"type": "tool", "name": choice.get("function", {}).get("name")} if isinstance(choice, dict) else {"type": choice}
        if request.diagnostics_enabled:
            kwargs["diagnostics"] = {"previous_message_id": request.diagnostics_previous_message_id}
        try:
            client = self._get_client()
            endpoint = client.beta.messages if request.diagnostics_enabled else client.messages
            try:
                response = await asyncio.wait_for(endpoint.create(**kwargs), timeout=request.timeout)
            except Exception as exc:
                # A server that does not recognize diagnostics can still serve
                # the original completion. Do not retry rate limits or network
                # errors, where completion may already have been accepted.
                status = getattr(exc, "status_code", None)
                message = str(exc).lower()
                unsupported = status == 400 and any(term in message for term in ("diagnostics", "previous_message_id", "unknown parameter"))
                if not (request.diagnostics_enabled and unsupported):
                    raise
                kwargs.pop("diagnostics", None)
                response = await asyncio.wait_for(client.messages.create(**kwargs), timeout=request.timeout)
                mapped = self._map_response(response, request.model_id)
                mapped.diagnostics = {"_unavailable": True}
                return mapped
            return self._map_response(response, request.model_id)
        except asyncio.TimeoutError as exc:
            raise ModelTimeoutError(f"Model request exceeded {request.timeout:.1f}s") from exc
        except (ProviderError, ModelTimeoutError):
            raise
        except Exception as exc:
            message = str(exc).lower()
            if "429" in message or "rate limit" in message:
                raise RateLimitError("Anthropic rate limit reached") from exc
            if "401" in message or "authentication" in message or "api key" in message:
                raise ProviderError("Anthropic authentication failed", code="invalid_api_key") from exc
            reason = " ".join(redact_secrets(str(exc)).split())[:240]
            raise ProviderError(f"Anthropic request failed: {reason}", code="provider_request_failed") from exc

    async def count_tokens(self, request: ProviderRequest) -> int | None:
        """Ask Anthropic for an exact input estimate only on near-limit requests."""
        counter = getattr(self._get_client().messages, "count_tokens", None)
        if not callable(counter):
            return None
        system, messages, tools = self._request_parts(request, prompt_caching_enabled=self.prompt_caching_enabled)
        kwargs: dict[str, Any] = {"model": request.model_id, "messages": messages}
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        try:
            result = await asyncio.wait_for(counter(**kwargs), timeout=min(request.timeout, 10.0))
            value = getattr(result, "input_tokens", None)
            return int(value) if value is not None and int(value) >= 0 else None
        except Exception:
            # The local estimate remains a safe fallback; token counting must
            # never prevent a normal completion when unavailable.
            return None

    async def stream(self, request: ProviderRequest) -> AsyncIterator[str]:
        system, messages, tools = self._request_parts(request, prompt_caching_enabled=self.prompt_caching_enabled)
        kwargs: dict[str, Any] = {"model": request.model_id, "max_tokens": request.max_tokens, "messages": messages}
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        kwargs["timeout"] = request.timeout
        self.last_stream_usage = TokenUsage()
        self.last_stream_message_id = None
        self.last_stream_diagnostics = None
        if request.diagnostics_enabled:
            kwargs["diagnostics"] = {"previous_message_id": request.diagnostics_previous_message_id}
        yielded_text = False
        try:
            client = self._get_client()
            endpoint = client.beta.messages if request.diagnostics_enabled else client.messages
            async with endpoint.stream(**kwargs) as stream:
                async for text in stream.text_stream:
                    yielded_text = True
                    yield text
                final = await stream.get_final_message()
                mapped = self._map_response(final, request.model_id)
                self.last_stream_usage = mapped.usage
                self.last_stream_message_id = mapped.message_id
                self.last_stream_diagnostics = mapped.diagnostics
        except Exception as exc:
            message = str(exc).lower()
            unsupported = getattr(exc, "status_code", None) == 400 and any(
                term in message for term in ("diagnostics", "previous_message_id", "unknown parameter")
            )
            if request.diagnostics_enabled and unsupported and not yielded_text:
                try:
                    fallback_kwargs = dict(kwargs)
                    fallback_kwargs.pop("diagnostics", None)
                    async with client.messages.stream(**fallback_kwargs) as stream:
                        async for text in stream.text_stream:
                            yielded_text = True
                            yield text
                        final = await stream.get_final_message()
                    mapped = self._map_response(final, request.model_id)
                    self.last_stream_usage = mapped.usage
                    self.last_stream_message_id = mapped.message_id
                    self.last_stream_diagnostics = {"_unavailable": True}
                    return
                except Exception as fallback_exc:
                    exc = fallback_exc
            if isinstance(exc, (ProviderError, ModelTimeoutError)):
                raise
            reason = " ".join(redact_secrets(str(exc)).split())[:240]
            raise ProviderError(f"Anthropic streaming request failed: {reason}", code="provider_request_failed") from exc
