"""Native Anthropic Messages API adapter.

The adapter speaks Anthropic's native content-block protocol and normalizes
tool calls into the provider-neutral contract consumed by AgentLoop.  It does
not make a request when the gateway's spending gate is closed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from backend.core.exceptions import ModelTimeoutError, ProviderError
from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.core.security import redact_secrets

from .base_provider import BaseProvider
from .errors import classify_provider_error
from backend.services.tool_protocol import normalize_tool_history, validate_anthropic_history


logger = logging.getLogger(__name__)


class AnthropicProvider(BaseProvider):
    name = "anthropic"
    is_live = True
    base_url = "https://api.anthropic.com"
    api_version = "2023-06-01"

    def __init__(self, api_key: str | None, *, base_url: str | None = None):
        self.api_key = api_key
        self.base_url = (base_url or self.base_url).rstrip("/")

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ProviderError("ANTHROPIC_API_KEY is not configured", code="missing_api_key", category="auth")
        return {
            "x-api-key": self.api_key,
            "anthropic-version": self.api_version,
            "content-type": "application/json",
        }

    @staticmethod
    def _safe_error_body(response: httpx.Response | None) -> str:
        """Return the complete provider error body without credential material."""
        if response is None:
            return ""
        try:
            return redact_secrets(response.text)
        except Exception:
            return ""

    @classmethod
    def _log_http_error(cls, response: httpx.Response | None, *, stream: bool = False) -> str:
        body = cls._safe_error_body(response)
        if response is not None and response.status_code == 400:
            label = "Anthropic stream HTTP 400" if stream else "Anthropic HTTP 400"
            logger.error("%s response body: %s", label, body or "<empty>")
        return body

    @staticmethod
    def _text_block(content: Any) -> dict[str, Any]:
        if isinstance(content, str):
            return {"type": "text", "text": content}
        return content

    @classmethod
    def _messages(cls, messages: list[dict[str, Any]], metadata: dict[str, Any]) -> tuple[str | list[dict[str, Any]] | None, list[dict[str, Any]]]:
        validate_anthropic_history(messages)
        system_parts: list[dict[str, Any]] = []
        converted: list[dict[str, Any]] = []
        canonical = normalize_tool_history(messages)
        index = 0
        while index < len(canonical):
            message = canonical[index]
            role = str(message.get("role", "user"))
            content = message.get("content", "")
            if role == "system":
                system_parts.append(cls._text_block(content))
                index += 1
                continue
            if role == "tool":
                # A standalone tool result can occur only in a legacy or
                # externally supplied transcript. Keep it valid, but normal
                # agent turns are grouped below with all results in one user
                # message immediately following the assistant tool_use turn.
                converted.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": str(message.get("tool_call_id", "tool-result")), "content": str(content)}]})
                index += 1
                continue
            blocks: list[dict[str, Any]] = []
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "image_url":
                        url = item.get("image_url", {}).get("url", "") if isinstance(item.get("image_url"), dict) else ""
                        if str(url).startswith("data:"):
                            header, encoded = str(url).split(",", 1)
                            media_type = header.split(";", 1)[0].removeprefix("data:")
                            blocks.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": encoded}})
                        continue
                    if isinstance(item, dict):
                        blocks.append(item)
            else:
                text = str(content)
                if text:
                    blocks.append({"type": "text", "text": text})
            for call in message.get("tool_calls", []) or []:
                function = call.get("function", {}) if isinstance(call, dict) else {}
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {}
                blocks.append({"type": "tool_use", "id": call.get("id", "tool-call"), "name": function.get("name", ""), "input": arguments})
            converted.append({"role": "assistant" if role == "assistant" else "user", "content": blocks or [{"type": "text", "text": ""}]})
            if role == "assistant" and message.get("tool_calls"):
                expected = [str(call.get("id", "tool-call")) for call in message.get("tool_calls", []) if isinstance(call, dict)]
                results: list[dict[str, Any]] = []
                cursor = index + 1
                while cursor < len(canonical) and canonical[cursor].get("role") == "tool":
                    result = canonical[cursor]
                    if str(result.get("tool_call_id", "")) not in expected:
                        break
                    results.append({"type": "tool_result", "tool_use_id": str(result.get("tool_call_id")), "content": str(result.get("content", ""))})
                    cursor += 1
                if results:
                    converted.append({"role": "user", "content": results})
                    index = cursor
                    continue
            index += 1
        if metadata.get("enable_prompt_caching") and system_parts:
            system_parts[-1]["cache_control"] = {"type": "ephemeral"}
        if not system_parts:
            system: str | list[dict[str, Any]] | None = None
        elif len(system_parts) == 1 and set(system_parts[0]) <= {"type", "text"}:
            system = str(system_parts[0]["text"])
        else:
            system = system_parts
        return system, converted

    @staticmethod
    def _tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
        if not tools:
            return None
        normalized: list[dict[str, Any]] = []
        for item in tools:
            function = item.get("function", item)
            if not isinstance(function, dict):
                continue
            tool = {
                "name": function.get("name", ""),
                "description": function.get("description", ""),
                "input_schema": function.get("parameters", function.get("input_schema", {"type": "object", "properties": {}})),
            }
            if function.get("strict") or item.get("strict"):
                tool["strict"] = True
            normalized.append(tool)
        return normalized

    @staticmethod
    def _response_format(response_format: dict[str, Any] | None) -> tuple[dict[str, Any] | None, str | None]:
        if not response_format:
            return None, None
        if response_format.get("type") == "json_schema":
            return {"format": {"type": "json_schema", "schema": response_format.get("schema", {})}}, None
        if response_format.get("type") == "json_object":
            return None, "Return a single valid JSON object and no markdown fences."
        return None, None

    @staticmethod
    def _rate_limit_metadata(headers: httpx.Headers) -> dict[str, Any]:
        """Keep only safe provider telemetry; never persist auth headers."""
        allowed_prefixes = ("anthropic-ratelimit-", "anthropic-priority-")
        allowed_exact = {"retry-after", "anthropic-workspace-id"}
        values = {
            key.lower(): value
            for key, value in headers.items()
            if key.lower().startswith(allowed_prefixes) or key.lower() in allowed_exact
        }
        return {"rate_limits": values} if values else {}

    @staticmethod
    def _normalize_response(payload: dict[str, Any], model_id: str, provider_metadata: dict[str, Any] | None = None) -> ProviderResponse:
        content = payload.get("content") or []
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for block in content:
            if block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            elif block.get("type") == "tool_use":
                tool_calls.append({
                    "id": block.get("id", "tool-call"),
                    "type": "function",
                    "function": {"name": block.get("name", ""), "arguments": json.dumps(block.get("input", {}), ensure_ascii=False)},
                })
        raw_usage = payload.get("usage") or {}
        usage = TokenUsage(
            prompt_tokens=int(raw_usage.get("input_tokens", 0) or 0),
            completion_tokens=int(raw_usage.get("output_tokens", 0) or 0),
            total_tokens=int(raw_usage.get("input_tokens", 0) or 0) + int(raw_usage.get("output_tokens", 0) or 0),
            cache_read_input_tokens=int(raw_usage.get("cache_read_input_tokens", 0) or 0),
            cache_creation_input_tokens=int(raw_usage.get("cache_creation_input_tokens", 0) or 0),
        )
        return ProviderResponse(
            content="\n".join(text_parts),
            model=str(payload.get("model") or model_id),
            usage=usage,
            tool_calls=tool_calls,
            raw=payload,
            provider_metadata=provider_metadata or {},
            stop_reason=str(payload.get("stop_reason")) if payload.get("stop_reason") else None,
        )

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        system, messages = self._messages(request.messages, request.metadata)
        output_config, json_instruction = self._response_format(request.response_format)
        if json_instruction:
            if system is None:
                system = json_instruction
            elif isinstance(system, str):
                system = f"{system}\n\n{json_instruction}"
        body: dict[str, Any] = {
            "model": request.model_id,
            "max_tokens": request.max_tokens or 8_192,
            "messages": messages,
        }
        if system is not None:
            body["system"] = system
        if request.tools:
            body["tools"] = self._tools(request.tools)
        if request.tool_choice is not None and request.tool_choice != "auto":
            if isinstance(request.tool_choice, dict):
                body["tool_choice"] = {"type": "tool", "name": request.tool_choice.get("function", {}).get("name", "")}
            elif request.tool_choice == "none":
                body["tool_choice"] = {"type": "none"}
        if output_config:
            body["output_config"] = output_config
        try:
            async with httpx.AsyncClient(timeout=request.timeout) as client:
                response = await client.post(f"{self.base_url}/v1/messages", headers=self._headers(), json=body)
                response.raise_for_status()
                response_headers = getattr(response, "headers", httpx.Headers())
                return self._normalize_response(response.json(), request.model_id, self._rate_limit_metadata(response_headers))
        except asyncio.TimeoutError as exc:
            raise ModelTimeoutError("Anthropic request timed out", code="timeout", category="timeout") from exc
        except Exception as exc:
            response = exc.response if isinstance(exc, httpx.HTTPStatusError) else None
            error_body = self._log_http_error(response)
            normalized = classify_provider_error(exc)
            detail = error_body or normalized.body or redact_secrets(str(normalized))
            normalized = classify_provider_error(ProviderError(detail, code=normalized.code, category=normalized.category, status_code=normalized.status_code, body=detail))
            raise ProviderError(f"Anthropic {normalized.category}: {detail}", code=normalized.code, category=normalized.category, retry_after_seconds=normalized.retry_after_seconds, status_code=normalized.status_code, body=error_body or normalized.body) from exc

    async def stream(self, request: ProviderRequest) -> AsyncIterator[dict[str, Any]]:
        system, messages = self._messages(request.messages, request.metadata)
        body: dict[str, Any] = {"model": request.model_id, "max_tokens": request.max_tokens or 8_192, "messages": messages, "stream": True}
        if system is not None:
            body["system"] = system
        if request.tools:
            body["tools"] = self._tools(request.tools)
        try:
            async with httpx.AsyncClient(timeout=request.timeout) as client:
                async with client.stream("POST", f"{self.base_url}/v1/messages", headers=self._headers(), json=body) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line.removeprefix("data:").strip()
                        if raw and raw != "[DONE]":
                            yield json.loads(raw)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            response = exc.response if isinstance(exc, httpx.HTTPStatusError) else None
            error_body = self._log_http_error(response, stream=True)
            normalized = classify_provider_error(exc)
            detail = error_body or normalized.body or redact_secrets(str(normalized))
            normalized = classify_provider_error(ProviderError(detail, code=normalized.code, category=normalized.category, status_code=normalized.status_code, body=detail))
            raise ProviderError(f"Anthropic stream {normalized.category}: {detail}", code=normalized.code, category=normalized.category, retry_after_seconds=normalized.retry_after_seconds, status_code=normalized.status_code, body=error_body or normalized.body) from exc

    async def list_models(self) -> list[str]:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"{self.base_url}/v1/models", headers=self._headers())
            response.raise_for_status()
            return [str(item.get("id")) for item in response.json().get("data", []) if item.get("id")]
