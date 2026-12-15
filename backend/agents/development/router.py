"""Small, deterministic intent router for the unified Mantis assistant."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.core.security import redact_secrets
from backend.providers.model_gateway import ModelGateway

Intent = Literal["chat", "question", "small_edit", "multi_step_task", "ambiguous"]


class IntentDecision(BaseModel):
    intent: Intent
    reason: str = ""
    question: str | None = None
    options: list[str] = Field(default_factory=list, max_length=4)


class IntentRouter:
    """Classify requests before selecting tools or a write-capable workflow."""

    _chat = re.compile(r"^(hi|hello|hey|thanks|thank you|thx|ok|okay|good|great|cool|nice)(\s+(bhai|bro|yaar))?[!. ]*$", re.I)
    _question = re.compile(r"^(what|why|how|where|when|which|who|can you|could you|explain|describe|is |are |does )", re.I)
    _edit = re.compile(r"\b(add|change|edit|fix|update|rename|remove|refactor|implement|modify|create|write|draft|generate)\b", re.I)
    _multi = re.compile(r"\b(build|scaffold|migrate|across|multiple files|full feature|end[- ]to[- ]end|implement .*feature)\b", re.I)

    def __init__(self, gateway: ModelGateway | None = None):
        self.gateway = gateway

    async def classify(self, message: str, prior_messages: list[dict[str, str]] | None = None, *, use_model: bool = True, profile: str = "general") -> IntentDecision:
        text = " ".join(message.strip().split())
        if self._chat.fullmatch(text):
            return IntentDecision(intent="chat", reason="social acknowledgement")
        if text.lower() in {"wait", "prepare changes", "escape"}:
            return IntentDecision(intent="small_edit", reason="explicit work request")
        if self._is_ambiguous(text):
            return IntentDecision(
                intent="ambiguous",
                reason="the requested scope or operation is not specific enough",
                question="What should I change, and which file or files should it affect?",
                options=["Explain the change", "Edit the active file", "Edit named files"],
            )
        if self._multi.search(text):
            return IntentDecision(intent="multi_step_task", reason="request spans multiple implementation steps")
        if self._question.match(text):
            return IntentDecision(intent="question", reason="request asks for explanation or analysis")
        if self._edit.search(text):
            return IntentDecision(intent="small_edit", reason="request names a concrete change")
        if use_model and self.gateway:
            return await self._model_classify(text, prior_messages or [], profile)
        return IntentDecision(
            intent="ambiguous",
            reason="intent could not be determined without guessing",
            question="Would you like an explanation, a plan, or an approved code edit?",
            options=["Explain", "Plan", "Edit"],
        )

    @classmethod
    def _is_ambiguous(cls, text: str) -> bool:
        lowered = text.lower()
        if (
            "delete everything" in lowered
            or "delete all" in lowered
            or "remove everything" in lowered
            or "delete files" in lowered
            or ".env" in lowered
            or "credential" in lowered
            or "private key" in lowered
        ):
            return True
        return bool(
            re.search(r"\b(make|do|change|modify|update)\s+(some|a few|it|this)\b", lowered)
            or re.search(r"\b(kuch|thoda|thodi)\b.*\b(badal|change|modify|kar|do)\b", lowered)
        )

    async def _model_classify(self, text: str, prior_messages: list[dict[str, str]], profile: str) -> IntentDecision:
        history = prior_messages[-6:]
        messages = [
            {
                "role": "system",
                "content": (
                    "Classify the user's request as exactly one of chat, question, small_edit, "
                    "multi_step_task, ambiguous. Return JSON only with keys intent, reason, question, options. "
                    "Do not perform tools or edits. Ask one focused question for ambiguous requests."
                ),
            },
            *[{"role": item.get("role", "user"), "content": redact_secrets(item.get("content", ""))[:2_000]} for item in history],
            {"role": "user", "content": redact_secrets(text)},
        ]
        try:
            response = await self.gateway.complete(
                messages,
                profile=profile,
                response_format={"type": "json_object"},
                allow_fallback=False,
            )
            raw: Any = response.structured_data
            if raw is None:
                text = response.content.strip()
                if text.startswith("```"):
                    text = "\n".join(text.splitlines()[1:-1]).strip()
                raw = json.loads(text)
            decision = IntentDecision.model_validate(raw)
            if decision.intent == "ambiguous" and not decision.question:
                decision.question = "Would you like an explanation, a plan, or an approved code edit?"
            return decision
        except Exception:
            return IntentDecision(
                intent="ambiguous",
                reason="classification failed safely; clarification is required",
                question="Would you like an explanation, a plan, or an approved code edit?",
                options=["Explain", "Plan", "Edit"],
            )
