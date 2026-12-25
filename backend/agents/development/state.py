"""Typed state boundary reserved for the future Mantis LangGraph workflow."""

from typing import Literal, TypedDict


class DevelopmentState(TypedDict, total=False):
    session_id: str
    task_id: str
    mode: Literal["ask", "plan", "edit", "agent"]
    user_request: str
    context_files: list[str]
    proposed_changes: list[dict[str, str]]
    approval_required: bool
    errors: list[str]
    messages: list[dict[str, str]]
    context_bundle_owned: bool
    allow_model_fallback: bool
    context_bundle_factory: object
    answer: str
    model_used: str
    provider: str
    provider_metadata: dict[str, object]
    usage: dict[str, int]
    latency_ms: float

