"""Single mapping from AgentLoop/provider outcomes to lifecycle states."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.core.exceptions import ProviderError
from backend.providers.errors import classify_provider_error


class UnknownAgentOutcomeError(ValueError):
    """Raised when a provider or loop adds an outcome without a state mapping."""


@dataclass(frozen=True)
class AgentResultDecision:
    state: str
    reason: str = ""
    provider_error: str | None = None
    next_retry_at: float | None = None


class AgentResultHandler:
    """Map every loop result and provider stop reason exactly once."""

    _stop_reasons = {"end_turn", "stop", "completed", "finish", "tool_use", "max_tokens", "length"}

    @classmethod
    def handle(
        cls,
        result: Any | None = None,
        *,
        provider_error: BaseException | None = None,
        stop_reason: str | None = None,
    ) -> AgentResultDecision:
        if provider_error is not None:
            normalized = classify_provider_error(provider_error)
            if normalized.category in {"rate_limited", "usage_limit"}:
                return AgentResultDecision(
                    "waiting_for_provider",
                    reason=str(normalized),
                    provider_error=str(normalized),
                    next_retry_at=getattr(normalized, "next_retry_at", None),
                )
            return AgentResultDecision("failed", reason=str(normalized), provider_error=str(normalized))

        if result is None:
            raise UnknownAgentOutcomeError("AgentLoop returned no result and no provider error.")

        metadata = getattr(result, "provider_metadata", None) or {}
        resolved_stop_reason = stop_reason or getattr(result, "stop_reason", None) or metadata.get("stop_reason")
        if resolved_stop_reason:
            normalized_stop_reason = str(resolved_stop_reason).strip().lower()
            if normalized_stop_reason not in cls._stop_reasons:
                raise UnknownAgentOutcomeError(f"Unknown provider stop_reason: {resolved_stop_reason!r}")
        else:
            normalized_stop_reason = ""

        if getattr(result, "cancelled", False):
            return AgentResultDecision("cancelled", reason="Agent execution was cancelled.")
        if getattr(result, "provider_error", None):
            category = str(getattr(result, "provider_metadata", {}).get("error_category", ""))
            if category in {"rate_limited", "usage_limit"}:
                return AgentResultDecision(
                    "waiting_for_provider",
                    reason=str(result.provider_error),
                    provider_error=str(result.provider_error),
                    next_retry_at=getattr(result, "next_retry_at", None),
                )
            return AgentResultDecision("failed", reason=str(result.provider_error), provider_error=str(result.provider_error))
        if getattr(result, "pending_question", None):
            return AgentResultDecision("waiting_for_user", reason=str(result.pending_question))
        if getattr(result, "pending_command", None) is not None or getattr(result, "change_set", None) is not None:
            return AgentResultDecision("waiting_for_approval", reason="Approval is required before continuing.")
        if getattr(result, "budget_reason", None):
            return AgentResultDecision("failed", reason=str(result.budget_reason))
        if normalized_stop_reason in {"max_tokens", "length"}:
            return AgentResultDecision("failed", reason=f"Provider stopped at its output limit ({normalized_stop_reason}).")
        if not str(getattr(result, "summary", "") or "").strip() and normalized_stop_reason not in {"tool_use"}:
            return AgentResultDecision("failed", reason="AgentLoop returned no user-visible result.")
        return AgentResultDecision("completed", reason=str(getattr(result, "summary", "") or "").strip())
