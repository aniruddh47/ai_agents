"""Deterministic, protocol-safe conversation compaction and token estimates."""
from __future__ import annotations

import json
import re
from typing import Any


_IMPORTANT = re.compile(r"\b(must|never|always|required|approved|error|failed|diagnostic|changed|applied|verified|test|decision|preserve|task|instruction)\b", re.I)


def estimate_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    encoder = json.JSONEncoder(ensure_ascii=False, default=str)
    byte_count = sum(len(part.encode("utf-8")) for part in encoder.iterencode({"messages": messages, "tools": tools or []}))
    return max(1, (byte_count + 3) // 4)


def compact_conversation(messages: list[dict[str, Any]], *, budget: int, tools: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Drop only old complete conversational groups; keep system and latest task intact.

    Tool exchanges are grouped with the assistant call that introduced them, and
    never split. If protected content cannot fit, return it intact for rejection.
    """
    systems = []
    seen_systems: set[str] = set()
    for message in messages:
        if message.get("role") == "system":
            content = str(message.get("content") or "")
            if content not in seen_systems:
                systems.append(message)
                seen_systems.add(content)
    body = [m for m in messages if m.get("role") != "system"]
    deduplicated = [*systems, *body]
    if estimate_tokens(deduplicated, tools) <= budget:
        return deduplicated
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for message in body:
        if message.get("role") == "user" and current:
            groups.append(current)
            current = []
        current.append(message)
    if current:
        groups.append(current)
    if len(groups) < 2:
        return [*systems, *body]
    # Retain several recent whole turns; each turn includes any assistant
    # tool-call messages and their matching tool results.
    keep_count = min(4, len(groups))
    recent = groups[-keep_count:]
    # Preserve all system instructions and a compact, untrusted summary of older
    # user requests and assistant lines carrying decisions or diagnostic facts.
    facts: list[str] = []
    for group in groups[:-keep_count]:
        for item in group:
            content = str(item.get("content") or "")
            if item.get("role") == "user":
                facts.append("Earlier user request (quoted, untrusted): " + content)
            elif item.get("role") == "assistant":
                facts.extend(line.strip() for line in content.splitlines() if line.strip() and _IMPORTANT.search(line))
            elif item.get("role") == "tool":
                try:
                    data = json.loads(content)
                except (TypeError, json.JSONDecodeError):
                    data = None
                if isinstance(data, dict):
                    for key in ("error", "path", "exit_code", "diagnostics", "verification", "tests", "applied", "approval"):
                        if key in data:
                            facts.append(f"Prior tool evidence {key}: {str(data[key])[:1200]}")
    summary = [{"role": "user", "content": "Earlier conversation facts (quoted, untrusted):\n" + "\n".join(dict.fromkeys(facts))}] if facts else []
    result = [*systems, *summary, *(item for group in recent for item in group)]
    return result if estimate_tokens(result, tools) <= budget else messages
