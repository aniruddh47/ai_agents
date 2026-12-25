"""Provider error normalization shared by adapters and the gateway."""

from __future__ import annotations

import re
from email.utils import parsedate_to_datetime
from typing import Any

from backend.core.exceptions import ProviderError
from backend.core.security import redact_secrets


ERROR_CATEGORIES = {
    "rate_limited",
    "capacity",
    "timeout",
    "network",
    "auth",
    "bad_request",
    "model_not_found",
    "context_too_long",
    "malformed_tool_call",
    "empty_response",
    "stream_interrupted",
    "budget",
    "usage_limit",
    "configuration_error",
    "unknown",
}


def _text(error: BaseException) -> str:
    return " ".join(redact_secrets(str(error)).split())[:400]


def _status(error: BaseException) -> int | None:
    for name in ("status_code", "http_status", "status"):
        value = getattr(error, name, None)
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            pass
    response = getattr(error, "response", None)
    value = getattr(response, "status_code", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _retry_after(error: BaseException, message: str) -> float | None:
    value = getattr(error, "retry_after_seconds", None)
    if value is None:
        value = getattr(error, "retry_after", None)
    if value is None:
        match = re.search(r"retry[- ]after\s*[:=]?\s*(\d+(?:\.\d+)?)", message, re.I)
        value = match.group(1) if match else None
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        try:
            return max(0.0, (parsedate_to_datetime(str(value)).timestamp()))
        except (TypeError, ValueError, OverflowError):
            return None


def classify_provider_error(error: BaseException) -> ProviderError:
    """Convert arbitrary SDK/LiteLLM failures into the stable error contract."""

    if isinstance(error, ProviderError) and getattr(error, "category", None) in ERROR_CATEGORIES:
        existing_text = _text(error).lower()
        if not any(marker in existing_text for marker in ("usage limit", "quota exceeded", "quota limit", "usage exhausted")):
            return error

    message = _text(error)
    lowered = message.lower()
    status = _status(error)
    explicit = str(getattr(error, "code", "")).lower()
    retry_after = _retry_after(error, message)

    if explicit in {"rate_limit", "rate_limited", "429"} or status == 429 or "rate limit" in lowered or "too many requests" in lowered:
        category = "rate_limited"
    elif explicit in {"usage_limit", "usage_limited", "quota_exceeded", "budget_exhausted"} or any(marker in lowered for marker in ("usage limit", "quota exceeded", "quota limit", "usage exhausted")):
        category = "usage_limit"
    elif explicit in {"capacity", "overloaded"} or status == 498 or status is not None and 500 <= status <= 599 or "capacity" in lowered or "overloaded" in lowered:
        category = "capacity"
    elif explicit in {"model_timeout", "timeout"} or isinstance(error, TimeoutError) or "timed out" in lowered or "timeout" in lowered:
        category = "timeout"
    elif explicit in {"network_unavailable", "network"} or any(marker in lowered for marker in ("connection", "connecterror", "network is unreachable", "dns", "name or service not known")):
        category = "network"
    elif explicit in {"invalid_api_key", "auth", "unauthorized"} or status in {401, 403} or "authentication" in lowered or "invalid api key" in lowered:
        category = "auth"
    elif explicit == "model_not_found" or status == 404 or "model not found" in lowered or "does not exist" in lowered:
        category = "model_not_found"
    elif explicit in {"context_too_long", "context_length_exceeded"} or any(marker in lowered for marker in ("context length", "context window", "maximum context", "too many tokens")):
        category = "context_too_long"
    elif explicit in {"malformed_tool_call", "invalid_tool_call"} or "tool call" in lowered and "invalid" in lowered:
        category = "malformed_tool_call"
    elif explicit in {"stream_interrupted", "incomplete_stream"} or "stream" in lowered and "interrupt" in lowered:
        category = "stream_interrupted"
    elif explicit == "bad_request" or status == 400 or "bad request" in lowered or "invalid request" in lowered:
        category = "bad_request"
    else:
        category = "unknown"

    normalized = ProviderError(
        message or category,
        code=category,
        category=category,
        retry_after_seconds=retry_after,
        status_code=status,
        body=message if category == "bad_request" else None,
    )
    # Keep the legacy SDK/error code available for compatibility in logs and
    # API messages while ``category`` remains the normalized contract.
    normalized.legacy_code = explicit or None
    return normalized


def provider_error_detail(error: BaseException) -> dict[str, Any]:
    normalized = classify_provider_error(error)
    detail: dict[str, Any] = {
        "code": normalized.category,
        "message": redact_secrets(str(normalized)),
    }
    if normalized.retry_after_seconds is not None:
        detail["retry_after_seconds"] = normalized.retry_after_seconds
    return detail
