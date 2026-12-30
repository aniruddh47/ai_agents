"""Provider-neutral normalization for assistant tool-call transcripts.

The agent stores OpenAI-shaped messages internally.  A persisted run can end
between an assistant tool-call turn and its results, so resume must repair that
boundary before handing history to any provider.
"""

from __future__ import annotations

import copy
import json
from typing import Any


def _tool_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    calls = message.get("tool_calls")
    if isinstance(calls, list):
        return calls
    content = message.get("content")
    if not isinstance(content, list):
        return []
    converted: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        converted.append(
            {
                "id": str(block.get("id") or "tool-call"),
                "type": "function",
                "function": {
                    "name": str(block.get("name") or ""),
                    "arguments": block.get("input") if isinstance(block.get("input"), str) else json.dumps(block.get("input") or {}),
                },
            }
        )
    return converted


def _normalized_call(call: Any, fallback_id: str) -> dict[str, Any]:
    value = copy.deepcopy(call) if isinstance(call, dict) else {}
    function = value.get("function") if isinstance(value.get("function"), dict) else {}
    call_id = str(value.get("id") or fallback_id)
    arguments = function.get("arguments", "{}")
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments or {})
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": str(function.get("name") or ""), "arguments": arguments},
    }


def normalize_tool_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Repair persisted tool turns while retaining their order and evidence.

    Every assistant tool-call group is followed immediately by one result
    message per call, in call order. Missing results are explicit interruptions
    rather than silently dropped calls. This makes resume safe after crashes,
    partial approvals, and redacted message persistence.
    """

    normalized: list[dict[str, Any]] = []
    index = 0
    while index < len(messages):
        original = messages[index]
        if not isinstance(original, dict):
            index += 1
            continue
        message = copy.deepcopy(original)
        role = str(message.get("role", "user"))
        message["role"] = role
        calls = _tool_calls(message) if role == "assistant" else []
        if not calls:
            normalized.append(message)
            index += 1
            continue

        calls = [_normalized_call(call, f"call_{index}_{call_index}") for call_index, call in enumerate(calls)]
        message["tool_calls"] = calls
        # Internal messages use text content; native Anthropic text blocks are
        # not needed after the tool calls have been extracted.
        if isinstance(message.get("content"), list):
            text = [str(block.get("text", "")) for block in message["content"] if isinstance(block, dict) and block.get("type") == "text"]
            message["content"] = "".join(text)
        normalized.append(message)

        expected = [str(call["id"]) for call in calls]
        found: dict[str, dict[str, Any]] = {}
        cursor = index + 1
        while cursor < len(messages):
            candidate = messages[cursor]
            if not isinstance(candidate, dict):
                break
            if candidate.get("role") == "tool":
                call_id = str(candidate.get("tool_call_id", ""))
                if call_id in expected and call_id not in found:
                    found[call_id] = copy.deepcopy(candidate)
                    cursor += 1
                    continue
            # A user/assistant message, or an unrelated tool result, must not
            # split the repaired result group.
            break

        for call_id in expected:
            normalized.append(
                found.get(
                    call_id,
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": "{\"error\":\"Tool call was interrupted before a result was persisted; resume from the current state.\"}",
                    },
                )
            )
        index = cursor
    return normalized


def validate_openai_tool_history(messages: list[dict[str, Any]]) -> None:
    """Reject the invalid pairing that OpenAI-compatible APIs reject."""

    index = 0
    while index < len(messages):
        message = messages[index]
        if not isinstance(message, dict) or message.get("role") != "assistant" or not _tool_calls(message):
            index += 1
            continue
        calls = _tool_calls(message)
        expected = [str(call.get("id", "")) for call in calls if isinstance(call, dict)]
        if not expected or any(not item for item in expected):
            raise ValueError("assistant tool_calls must have ids")
        found: list[str] = []
        cursor = index + 1
        while cursor < len(messages) and len(found) < len(expected):
            candidate = messages[cursor]
            if not isinstance(candidate, dict) or candidate.get("role") != "tool":
                break
            found.append(str(candidate.get("tool_call_id", "")))
            cursor += 1
        if found != expected:
            raise ValueError(f"tool_call ids {expected!r} require matching tool results immediately after the assistant message")
        index = cursor


def validate_scripted_history(messages: list[dict[str, Any]]) -> None:
    """Apply the strict Anthropic-shaped checks used by scripted models."""

    validate_openai_tool_history(messages)
    if messages and isinstance(messages[-1], dict) and messages[-1].get("role") == "assistant":
        raise ValueError("assistant prefill messages are not valid model input")


def validate_anthropic_history(messages: list[dict[str, Any]]) -> None:
    """Reject raw histories Anthropic would reject before normalization."""

    validate_openai_tool_history(messages)
    if messages and isinstance(messages[-1], dict) and messages[-1].get("role") == "assistant":
        raise ValueError("assistant prefill messages are not valid model input")

