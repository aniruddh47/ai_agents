"""Safe explanations for official Anthropic prompt-cache diagnostics."""

from __future__ import annotations

from typing import Any


_EXPLANATIONS = {
    "model_changed": (
        "The selected model changed between requests.",
        "Keep the model constant throughout a cached conversation.",
    ),
    "system_changed": (
        "The system prompt changed between requests.",
        "Check for timestamps, request IDs, or changing project metadata in the reusable system prompt.",
    ),
    "tools_changed": (
        "The tool definitions changed between requests.",
        "Check whether tools or their ordering/schema serialization changes between turns.",
    ),
    "messages_changed": (
        "An earlier message in the prompt changed, moved, or was removed.",
        "Check conversation history truncation, summaries, ordering, and tool-result serialization.",
    ),
    "previous_message_not_found": (
        "Anthropic could not find the previous diagnostic fingerprint.",
        "Ensure diagnostics is enabled on every turn and that both requests use the same Anthropic workspace; fingerprints expire.",
    ),
    "unavailable": (
        "Anthropic could not provide a prompt-prefix comparison for this request.",
        "Keep prompt-affecting request options stable and retry on a later turn if the comparison remains useful.",
    ),
}


def process_cache_diagnostic(diagnostics: Any, *, previous_message_id: str | None) -> dict[str, Any]:
    """Normalize result state without inferring a miss from token counts."""
    if diagnostics is None or (isinstance(diagnostics, dict) and diagnostics.get("_unavailable")):
        return {"status": "unavailable", "miss_reason": None, "cache_missed_input_tokens": None,
                "explanation": _EXPLANATIONS["unavailable"][0],
                "suggested_investigation": _EXPLANATIONS["unavailable"][1]}
    if previous_message_id is None:
        return {"status": "first_request", "miss_reason": None, "cache_missed_input_tokens": None,
                "explanation": "This is the first diagnostic request in the conversation.",
                "suggested_investigation": "No comparison is available until the next request."}
    if not isinstance(diagnostics, dict):
        return {"status": "unavailable", "miss_reason": None, "cache_missed_input_tokens": None,
                "explanation": _EXPLANATIONS["unavailable"][0],
                "suggested_investigation": _EXPLANATIONS["unavailable"][1]}
    if "cache_miss_reason" not in diagnostics:
        reason = None
        status = "no_divergence"
        missed = None
    elif diagnostics.get("cache_miss_reason") is None:
        reason = None
        status = "pending"
        missed = None
    else:
        reason_data = diagnostics.get("cache_miss_reason")
        reason = reason_data.get("type") if isinstance(reason_data, dict) else None
        if reason not in _EXPLANATIONS:
            reason = "unavailable"
            status = "unavailable"
            missed = None
        else:
            status = "reason_reported"
            missed_value = reason_data.get("cache_missed_input_tokens")
            missed = missed_value if isinstance(missed_value, int) and missed_value >= 0 else None
    if status in {"pending", "no_divergence"}:
        return {"status": status, "miss_reason": None, "cache_missed_input_tokens": None,
                "explanation": "No prompt-prefix divergence was reported." if status == "no_divergence" else "The comparison is still pending.",
                "suggested_investigation": "Check the diagnostics result on the next conversation turn." if status == "pending" else "Use returned cache-read tokens to assess whether prompt caching was read."}
    explanation, suggestion = _EXPLANATIONS[reason]
    return {"status": status, "miss_reason": reason, "cache_missed_input_tokens": missed,
            "explanation": explanation, "suggested_investigation": suggestion}
