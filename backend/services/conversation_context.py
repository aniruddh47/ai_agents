"""Deterministic, protocol-safe conversation compaction and token estimates."""
from __future__ import annotations

import json
import re
from typing import Any


_IMPORTANT = re.compile(
    r"\b(must|never|always|required|approved|approval|error|failed|diagnostic|changed|applied|verified|test|decision|preserve|task|instruction|pending)\b",
    re.I,
)
_SUMMARY_PREFIX = "Earlier completed tool rounds (untrusted evidence):"
_PROTECTED_TOOL_KEYS = (
    "path", "file", "files", "line", "line_number", "start_line", "end_line", "total_lines",
    "symbol", "symbols", "error", "errors", "diagnostics", "exit_code", "status", "tests",
    "verification", "approval", "applied", "changed_files", "diff", "stderr", "stdout", "content",
)


def estimate_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    encoder = json.JSONEncoder(ensure_ascii=False, default=str)
    byte_count = sum(len(part.encode("utf-8")) for part in encoder.iterencode({"messages": messages, "tools": tools or []}))
    return max(1, (byte_count + 3) // 4)


def preferred_input_budget(
    capacity: int,
    task: str,
    messages: list[dict[str, Any]],
    *,
    output_reserve: int = 8_192,
    safety_margin: int = 512,
    estimated_input_tokens: int | None = None,
    budget_overrides: dict[str, int] | None = None,
) -> tuple[int, str]:
    """Choose a soft, task-aware input target below the provider hard limit.

    This is a compaction threshold, not a truncation limit. Protected messages
    that cannot be safely compacted remain intact even when the target is
    exceeded. Small requests are unaffected because the gateway compacts only
    when the existing input is above the returned target.
    """
    hard = max(1, int(capacity) - max(1, int(output_reserve)) - max(0, int(safety_margin)))
    text = task.casefold()
    if re.fullmatch(r"\s*(?:hi|hello|hey|thanks|thank you|good morning|good afternoon)[!. ]*", text):
        target, category = 4_000, "greeting"
    elif any(word in text for word in ("selected code", "selection", "explain this snippet")):
        target, category = 16_000, "selected_code"
    elif any(word in text for word in ("repository", "repo", "codebase", "architecture", "whole project", "all modules")):
        target, category = 48_000, "repository_analysis"
    elif any(word in text for word in ("debug", "failing", "failure", "traceback", "diagnostic", "error")):
        target, category = 32_000, "debugging"
    elif any(word in text for word in ("multiple files", "multi-file", "several files", "across files")):
        target, category = 40_000, "multi_file"
    elif re.search(r"\b(?:file|module)\b|\.(?:py|ts|tsx|js|jsx)\b", text) or any(
        word in text for word in ("edit", "modify", "refactor", "implement", "change", "fix")
    ):
        target, category = 24_000, "focused_coding"
    else:
        target, category = 28_000, "general"

    if budget_overrides and category in budget_overrides:
        try:
            configured = int(budget_overrides[category])
        except (TypeError, ValueError):
            configured = 0
        if configured > 0:
            target = configured

    # Repeated tool rounds identify a long-running execution even when its
    # current instruction is short. Keep the working set bounded progressively.
    tool_call_round_count = sum(
        1 for message in messages
        if message.get("role") == "assistant" and message.get("tool_calls")
    )
    if tool_call_round_count >= 20:
        target, category = min(target, 12_000), "long_running"
    elif tool_call_round_count >= 10:
        target, category = min(target, 16_000), "long_running"
    elif tool_call_round_count >= 5:
        target, category = min(target, 20_000), "long_running"
        if budget_overrides and "long_running" in budget_overrides:
            try:
                configured = int(budget_overrides["long_running"])
            except (TypeError, ValueError):
                configured = 0
            if configured > 0:
                target = configured
    return max(1, min(hard, target)), category


def _tool_rounds(messages: list[dict[str, Any]]) -> tuple[list[list[dict[str, Any]]], set[int]]:
    """Return complete assistant tool-call groups and indices of unsafe groups."""
    rounds: list[list[dict[str, Any]]] = []
    unsafe: set[int] = set()
    index = 0
    while index < len(messages):
        message = messages[index]
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if not calls:
            index += 1
            continue
        expected = {str(call.get("id", "")) for call in calls}
        if not expected or "" in expected:
            unsafe.add(index)
            index += 1
            continue
        group = [message]
        found: set[str] = set()
        cursor = index + 1
        while cursor < len(messages) and found != expected:
            candidate = messages[cursor]
            # A subsequent model response before all results means this group
            # cannot safely be compacted as a complete protocol unit.
            if candidate.get("role") == "assistant" and candidate.get("tool_calls"):
                break
            if candidate.get("role") == "tool":
                call_id = str(candidate.get("tool_call_id", ""))
                if call_id not in expected or call_id in found:
                    break
                found.add(call_id)
            group.append(candidate)
            cursor += 1
        if found == expected:
            rounds.append(group)
            index = cursor
        else:
            unsafe.add(index)
            index += 1
    return rounds, unsafe


def _short_text(value: Any, limit: int = 1_200) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    important = [line for line in lines if _IMPORTANT.search(line)]
    chosen = "\n".join((lines[:4] + important[:10] + lines[-3:]))
    if len(chosen) > limit:
        chosen = chosen[:limit]
    return chosen + f"\n[older evidence excerpted; {len(text)} characters originally]"


def _summarize_round(group: list[dict[str, Any]]) -> list[str]:
    facts: list[str] = []
    call_names: dict[str, str] = {}
    for call in group[0].get("tool_calls", []) or []:
        call_id = str(call.get("id", ""))
        function = call.get("function") or {}
        name = str(function.get("name", "tool"))
        call_names[call_id] = name
        arguments = function.get("arguments") or "{}"
        facts.append(f"Completed {name} call: {_short_text(arguments, 500)}")
    for message in group[1:]:
        if message.get("role") != "tool":
            continue
        name = call_names.get(str(message.get("tool_call_id", "")), "tool")
        content = message.get("content")
        try:
            data = json.loads(content) if isinstance(content, str) else content
        except (TypeError, json.JSONDecodeError):
            data = content
        if isinstance(data, dict):
            fields = {key: data[key] for key in _PROTECTED_TOOL_KEYS if key in data and data[key] not in (None, "", [], {})}
            # A read result needs enough code evidence to identify where to
            # reread, but old full file bodies do not need to repeat every turn.
            text = json.dumps(fields, ensure_ascii=False, default=str, separators=(",", ":"))
        else:
            text = str(data or "")
        facts.append(f"Result of completed {name} call: {_short_text(text, 2_000)}")
    return facts


def compact_conversation(
    messages: list[dict[str, Any]],
    *,
    budget: int,
    tools: list[dict[str, Any]] | None = None,
    known_input_tokens: int | None = None,
    keep_recent_rounds: int = 3,
) -> list[dict[str, Any]]:
    """Return the compacted transcript while preserving the historical API."""
    return compact_conversation_with_tokens(
        messages,
        budget=budget,
        tools=tools,
        known_input_tokens=known_input_tokens,
        keep_recent_rounds=keep_recent_rounds,
    )[0]


def compact_conversation_with_tokens(
    messages: list[dict[str, Any]],
    *,
    budget: int,
    tools: list[dict[str, Any]] | None = None,
    known_input_tokens: int | None = None,
    keep_recent_rounds: int = 3,
) -> tuple[list[dict[str, Any]], int]:
    """Compact once and return its token estimate, preserving current instructions.

    System messages are never synthesized from user or tool content. The first
    user task, every later user instruction, unresolved tool protocol groups,
    and the most recent complete tool rounds remain intact. RunStore continues
    to retain the full uncompressed event/message history independently.
    """
    systems: list[dict[str, Any]] = []
    seen_systems: set[str] = set()
    system_count = 0
    for message in messages:
        if message.get("role") == "system":
            system_count += 1
            content = str(message.get("content") or "")
            if content not in seen_systems:
                systems.append(message)
                seen_systems.add(content)
    body = [message for message in messages if message.get("role") != "system"]
    deduplicated = [*systems, *body]
    has_duplicate_systems = len(systems) != system_count
    initial_tokens = known_input_tokens if known_input_tokens is not None else estimate_tokens(deduplicated, tools)
    if initial_tokens <= budget:
        if has_duplicate_systems:
            compacted = deduplicated
            return compacted, estimate_tokens(compacted, tools)
        return messages, initial_tokens

    rounds, unsafe_indices = _tool_rounds(body)
    if not rounds:
        if has_duplicate_systems:
            compacted = deduplicated
            return compacted, estimate_tokens(compacted, tools)
        return messages, initial_tokens
    recent = rounds[-max(1, keep_recent_rounds):]
    recent_ids = {id(item) for group in recent for item in group}
    old_rounds = rounds[:-len(recent)] if len(rounds) > len(recent) else []
    old_ids = {id(item) for group in old_rounds for item in group}
    old_round_by_start_id = {id(group[0]): group for group in old_rounds}
    unsafe_objects = {id(body[index]) for index in unsafe_indices if index < len(body)}

    first_user = next((message for message in body if message.get("role") == "user"), None)
    latest_user = next((message for message in reversed(body) if message.get("role") == "user"), None)
    preserved: list[dict[str, Any]] = []
    summary_facts: list[str] = []
    for index, message in enumerate(body):
        if id(message) in recent_ids or id(message) in unsafe_objects:
            preserved.append(message)
            continue
        if message is first_user or message is latest_user:
            preserved.append(message)
            continue
        if id(message) in old_ids:
            # Emit the summary exactly where the first old round occurred.
            group = old_round_by_start_id.get(id(message))
            if group is not None:
                summary_facts.extend(_summarize_round(group))
            continue
        content = str(message.get("content") or "")
        # Existing summaries are carried forward verbatim; they are never
        # recursively summarized or duplicated on subsequent requests.
        if message.get("role") == "user" and content.startswith(_SUMMARY_PREFIX):
            preserved.append(message)
        elif message.get("role") == "assistant":
            important = [line.strip() for line in content.splitlines() if line.strip() and _IMPORTANT.search(line)]
            if important:
                summary_facts.extend(important[:12])
        else:
            # User follow-up instructions are requirements, so retain them
            # verbatim even when there are many of them.
            preserved.append(message)

    existing_summaries = [item for item in preserved if item.get("role") == "user" and str(item.get("content", "")).startswith(_SUMMARY_PREFIX)]
    existing_text = "\n".join(str(item.get("content", "")) for item in existing_summaries)
    novel_facts = list(dict.fromkeys(fact for fact in summary_facts if fact and fact not in existing_text))
    summary: list[dict[str, Any]] = []
    if novel_facts:
        summary = [{"role": "user", "content": _SUMMARY_PREFIX + "\n" + "\n".join(novel_facts)}]

    # Preserve original transcript order for all retained messages. The new
    # summary is inserted at the earliest compacted completed round.
    result_body: list[dict[str, Any]] = []
    inserted = False
    preserved_ids = {id(message) for message in preserved}
    for message in body:
        if id(message) in old_ids:
            if not inserted:
                result_body.extend(summary)
                inserted = True
            continue
        if id(message) in preserved_ids:
            result_body.append(message)
    if summary and not inserted:
        result_body.extend(summary)
    result = [*systems, *result_body]
    # If all required content plus recent protocol rounds do not fit, return
    # the original instead of dropping task requirements or unresolved state.
    result_tokens = estimate_tokens(result, tools)
    if result_tokens >= initial_tokens:
        if has_duplicate_systems:
            compacted = deduplicated
            return compacted, estimate_tokens(compacted, tools)
        return messages, initial_tokens
    return result, result_tokens
