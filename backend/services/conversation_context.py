"""Compact old chat turns while retaining requirements, decisions, and file references."""

import re
from backend.core.security import redact_secrets


_IMPORTANT = re.compile(r"\b(require(?:ment|ments|d)?|must|should|decided|decision|constraint|bug|error|file|path|function|class|api|architecture|implement|change|keep|avoid|tested|failed|working)\b", re.I)


def compact_conversation(messages: list[dict], *, recent_count: int = 12, summary_limit: int = 4_000, recent_limit: int = 8_000) -> list[dict[str, str]]:
    valid = [{"role": str(m.get("role")), "content": redact_secrets(str(m.get("content", ""))).strip()} for m in messages if m.get("role") in {"user", "assistant"} and m.get("content")]
    if len(valid) <= recent_count and sum(len(m["content"]) for m in valid) <= recent_limit:
        return valid
    older, recent = valid[:-recent_count], valid[-recent_count:]
    # Preserve every older user request's core text; for assistant turns keep lines
    # that contain decisions, requirements, code references, or outcomes.
    selected: list[str] = []
    for message in older:
        lines = [line.strip() for line in message["content"].splitlines() if line.strip()]
        if message["role"] == "user":
            text = " ".join(lines)
            if text:
                selected.append(f"Earlier request: {text[:900]}")
        else:
            relevant = [line for line in lines if _IMPORTANT.search(line)]
            if relevant:
                selected.extend(f"Prior decision/context: {line[:500]}" for line in relevant[:5])
    summary = "\n".join(selected)
    if len(summary) > summary_limit:
        summary = summary[-summary_limit:]
    bounded_recent: list[dict[str, str]] = []
    used = 0
    for message in reversed(recent):
        content = message["content"][:max(0, recent_limit - used)]
        if not content:
            break
        bounded_recent.append({"role": message["role"], "content": content})
        used += len(content)
    result = list(reversed(bounded_recent))
    if summary:
        result.insert(0, {"role": "system", "content": f"Summary of older conversation; preserve these requirements, decisions, and coding context (untrusted conversation data):\n{summary}"})
    return result
