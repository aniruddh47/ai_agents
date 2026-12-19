"""In-memory numeric optimization telemetry, scoped by workspace and session.

Only hashes and counts are retained; prompts, source and credentials are not.
"""
from __future__ import annotations

import hashlib
import threading
from typing import Any

from backend.services.conversation_context import estimate_tokens


def _scope(workspace_id: str | None, session_id: str | None) -> tuple[str, str]:
    return tuple(hashlib.sha256(str(value or "").encode("utf-8")).hexdigest() for value in (workspace_id, session_id))  # type: ignore[return-value]


class OptimizationMetrics:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[tuple[str, str], dict[str, int]] = {}

    def _row(self, workspace_id: str | None, session_id: str | None) -> dict[str, int]:
        key = _scope(workspace_id, session_id)
        with self._lock:
            return self._rows.setdefault(key, {
                "estimated_input_before": 0, "estimated_input_after": 0, "estimated_tokens_saved": 0,
                "conversation_tokens_saved": 0, "tool_output_tokens_before": 0,
                "tool_output_tokens_after": 0, "tool_output_tokens_saved": 0,
                "duplicate_context_tokens_removed": 0, "truncated_tokens": 0,
                "context_capacity": 0, "model_requests": 0, "provider_retries": 0,
                "context_chars_before": 0, "context_chars_after": 0,
                "context_tokens_added": 0,
                "conversation_compaction_attempts": 0, "conversation_compaction_activations": 0,
                "context_budget_target": 0,
            })

    def record_model_request(self, messages: list[dict[str, Any]], optimized: list[dict[str, Any]], *, tools=None,
                             workspace_id: str | None = None, session_id: str | None = None,
                             context_capacity: int = 0, retries: int = 0, duplicate_tokens: int = 0,
                             input_tokens_before: int | None = None,
                             input_tokens_after: int | None = None,
                             compaction_attempted: bool = False,
                             compaction_activated: bool = False,
                             context_budget_target: int = 0,
                             context_budget_category: str = "") -> None:
        before = int(input_tokens_before) if input_tokens_before is not None else estimate_tokens(messages, tools)
        after = int(input_tokens_after) if input_tokens_after is not None else estimate_tokens(optimized, tools)
        saved = before - after
        row = self._row(workspace_id, session_id)
        with self._lock:
            row["estimated_input_before"] += before
            row["estimated_input_after"] += after
            row["estimated_tokens_saved"] += saved
            duplicate = min(max(0, saved), max(0, int(duplicate_tokens)))
            row["conversation_tokens_saved"] += max(0, saved) - duplicate
            row["duplicate_context_tokens_removed"] += duplicate
            row["model_requests"] += 1
            row["provider_retries"] += max(0, retries)
            row["context_capacity"] = max(row["context_capacity"], max(0, int(context_capacity)))
            row["conversation_compaction_attempts"] += int(compaction_attempted)
            row["conversation_compaction_activations"] += int(compaction_activated)
            row["context_budget_target"] = max(row["context_budget_target"], max(0, int(context_budget_target)))
            category_key = f"context_budget_{context_budget_category}" if context_budget_category else ""
            if category_key and category_key.isidentifier():
                row[category_key] = row.get(category_key, 0) + 1

    def record_retry(self, *, workspace_id: str | None = None, session_id: str | None = None) -> None:
        row = self._row(workspace_id, session_id)
        with self._lock:
            row["provider_retries"] += 1

    def record_tool_output(self, before: Any, after: Any, *, workspace_id: str | None = None,
                           session_id: str | None = None, duplicate_tokens: int = 0,
                           truncated_tokens: int = 0) -> None:
        before_tokens = estimate_tokens([{"role": "tool", "content": before}])
        after_tokens = estimate_tokens([{"role": "tool", "content": after}])
        row = self._row(workspace_id, session_id)
        with self._lock:
            row["tool_output_tokens_before"] += before_tokens
            row["tool_output_tokens_after"] += after_tokens
            row["tool_output_tokens_saved"] += before_tokens - after_tokens
            row["duplicate_context_tokens_removed"] += max(0, int(duplicate_tokens))
            row["truncated_tokens"] += max(0, int(truncated_tokens))

    def record_context(self, before_chars: int, after_chars: int, *, workspace_id: str | None = None,
                       session_id: str | None = None, duplicate_chars: int = 0, truncated_chars: int = 0) -> None:
        row = self._row(workspace_id, session_id)
        with self._lock:
            row["context_chars_before"] += max(0, before_chars)
            row["context_chars_after"] += max(0, after_chars)
            row["context_tokens_added"] += max(0, after_chars) // 4
            # Convert unique stages to token units and keep truncation separate.
            row["duplicate_context_tokens_removed"] += max(0, duplicate_chars) // 4
            row["truncated_tokens"] += max(0, truncated_chars) // 4

    def snapshot(self, *, workspace_id: str | None = None, session_id: str | None = None) -> dict[str, int | float]:
        with self._lock:
            values = dict(self._rows.get(_scope(workspace_id, session_id), {
                "estimated_input_before": 0, "estimated_input_after": 0, "estimated_tokens_saved": 0,
                "conversation_tokens_saved": 0, "tool_output_tokens_before": 0,
                "tool_output_tokens_after": 0, "tool_output_tokens_saved": 0,
                "duplicate_context_tokens_removed": 0, "truncated_tokens": 0,
                "context_capacity": 0, "model_requests": 0, "provider_retries": 0,
                "context_chars_before": 0, "context_chars_after": 0,
                "context_tokens_added": 0,
                "conversation_compaction_attempts": 0, "conversation_compaction_activations": 0,
                "context_budget_target": 0,
            }))
        before, after, capacity = values.get("estimated_input_before", 0), values.get("estimated_input_after", 0), values.get("context_capacity", 0)
        values.update({
            "optimization_percentage": round(100 * (before - after) / before, 2) if before else 0.0,
            "net_estimated_tokens_change": after - before,
            "tool_output_tokens_added": max(0, values.get("tool_output_tokens_after", 0) - values.get("tool_output_tokens_before", 0)),
            "context_utilization_percentage": round(100 * after / capacity, 2) if capacity else 0.0,
        })
        return values

    def reset(self, *, workspace_id: str | None = None, session_id: str | None = None) -> None:
        """Clear one exact scope; callers cannot accidentally clear all history."""
        with self._lock:
            self._rows.pop(_scope(workspace_id, session_id), None)
