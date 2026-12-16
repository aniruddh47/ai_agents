"""Deterministic, explainable Claude model routing for Mantis A06."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RoutingDecision:
    requested: str
    selected: str
    reason: str
    opus_recommended: bool = False
    opus_requires_approval: bool = False

    def metadata(self) -> dict[str, Any]:
        return {
            "requested_model": self.requested,
            "selected_model": self.selected,
            "routing_reason": self.reason,
            "opus_recommended": self.opus_recommended,
            "opus_requires_approval": self.opus_requires_approval,
        }


class TaskComplexityRouter:
    """Route without an extra model call or keyword-only decision rule."""

    _simple = re.compile(r"\b(summary|summarize|explain|documentation|docs|commit message|classify|translate)\b", re.I)
    _complex = re.compile(r"\b(architecture|migration|migrate|performance|deadlock|dependency graph|cross[- ]module|repeated failure|large refactor|system design)\b", re.I)
    _implementation = re.compile(r"\b(add|build|create|implement|fix|refactor|update|modify|write|generate|debug)\b", re.I)

    def route(
        self,
        requested: str | None,
        task: str,
        *,
        intent: str | None = None,
        context_metadata: dict[str, Any] | None = None,
        previous_failures: int = 0,
    ) -> RoutingDecision:
        requested_value = (requested or "auto").strip().lower()
        context_metadata = context_metadata or {}
        previous_failures = max(previous_failures, int(context_metadata.get("previous_failures", 0) or 0))
        if str(context_metadata.get("previous_error_category", "")).lower() in {"network_error", "provider_error", "permission_error", "configuration_error", "dependency_error"}:
            # Infrastructure failures are evidence about the environment, not
            # task complexity. Do not turn them into an Opus escalation.
            previous_failures = 0
        if requested_value in {"haiku", "sonnet", "opus"}:
            if requested_value == "opus":
                return RoutingDecision(requested_value, "opus", "Manual Opus selection; explicit approval is required before execution.", opus_recommended=True, opus_requires_approval=True)
            return RoutingDecision(requested_value, requested_value, f"Manual {requested_value.title()} selection.")

        text = " ".join(task.split())
        files = context_metadata.get("files", []) or context_metadata.get("context_files_used", []) or []
        affected_files = len(files) if isinstance(files, list) and files else int(context_metadata.get("affected_files", 0) or 0)
        dependencies = context_metadata.get("dependencies", []) or []
        dependency_count = len(dependencies) if isinstance(dependencies, list) else int(context_metadata.get("dependency_count", 0) or 0)
        tool_failures = int(context_metadata.get("tool_failures", 0) or 0)
        complex_task = bool(self._complex.search(text)) or affected_files >= 8 or dependency_count >= 4 or previous_failures >= 2 or tool_failures >= 2
        simple_task = bool(self._simple.search(text)) and not self._implementation.search(text)
        if complex_task:
            return RoutingDecision("auto", "sonnet", "Opus recommended for high complexity; Sonnet selected pending explicit Opus approval.", True, True)
        if simple_task or intent in {"chat", "question"}:
            return RoutingDecision("auto", "haiku", "Selected Haiku for a short explanation or code understanding task.")
        return RoutingDecision("auto", "sonnet", "Selected Sonnet for regular software development work.")

