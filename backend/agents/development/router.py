"""Deterministic intent and task-steering router for Mantis A06."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.core.security import redact_secrets
from backend.providers.model_gateway import ModelGateway

Intent = Literal["chat", "question", "small_edit", "multi_step_task", "ambiguous"]
Control = Literal["none", "cancel", "status", "undo", "follow_up", "pause", "continue"]
Scope = Literal["unspecified", "frontend", "backend", "read_only"]
TaskKind = Literal[
    "general_conversation", "question", "project_analysis", "planning",
    "feature_implementation", "bug_investigation", "bug_fixing", "refactoring",
    "code_review", "testing", "documentation", "follow_up", "user_correction",
    "status_request", "git_inspection", "cancellation", "undo_request", "ambiguous",
]


class IntentDecision(BaseModel):
    intent: Intent
    task_kind: TaskKind = "question"
    reason: str = ""
    question: str | None = None
    options: list[str] = Field(default_factory=list, max_length=4)
    control: Control = "none"
    scope: Scope = "unspecified"
    language: Literal["english", "hindi", "hinglish", "other"] = "english"
    read_only: bool = False
    confidence: float = Field(default=0.8, ge=0, le=1)
    requires_context: bool = False


class IntentRouter:
    """Classify requests before selecting tools or a write-capable workflow."""

    _chat = re.compile(r"^(hi|hello|hey|thanks|thank you|thx|ok|okay|good|great|cool|nice)(\s+(bhai|bro|yaar))?[!. ]*$", re.I)
    _question = re.compile(r"^(what|why|how|where|when|which|who|can you|could you|explain|describe|is |are |does |tell me)", re.I)
    _edit = re.compile(r"\b(add|change|edit|fix|update|rename|remove|delete|hatao|refactor|implement|modify|create|write|generate|run|test)\b", re.I)
    _multi = re.compile(r"\b(build|scaffold|migrate|across|multiple files|full feature|full[- ]stack|end[- ]to[- ]end|implement .*feature|architecture)\b", re.I)
    _cancel = re.compile(r"^(stop|cancel|abort|ruk jao|roko|band karo|बस करो|रोक दो)$", re.I)
    _pause = re.compile(r"^(wait|pause|hold on|ruk|ठहरो)$", re.I)
    _continue = re.compile(r"^(continue|resume|carry on|aage karo|जारी रखो)$", re.I)
    _git_inspection = re.compile(
        r"\b(?:git\s+(?:status|diff|log|show|changes|compare)|(?:list|show)\s+(?:git\s+)?(?:local\s+|all\s+)?branches|current\s+(?:git\s+)?branch|what\s+branch|"
        r"(?:repository|repo|working tree)\s+status|(?:staged|unstaged)(?:\s+and\s+(?:staged|unstaged))?\s+(?:diff|changes)|"
        r"diff\s+(?:stat|statistics)|recent\s+commits?|commit\s+history|"
        r"(?:show|list|retrieve|get)\s+(?:the\s+)?(?:latest|last|recent)\s+\d*\s*(?:git\s+)?commits?|"
        r"changed\s+files|files\s+changed|"
        r"(?:changed|modified)\s+file\s+summar(?:y|ies)|branch\s+comparison|compare\s+branches|"
        r"compare\s+[A-Za-z0-9._/-]+\s+(?:with|against|to|and)\s+[A-Za-z0-9._/-]+)\b",
        re.I,
    )
    _git_mutation = re.compile(
        r"\b(?:stage|unstage|commit|create|switch|checkout|delete|merge|rebase|fetch|pull|push|stash|reset|discard)\b.*\b(?:git|branch|changes?|files?|repository|remote)\b|"
        r"\b(?:git\s+)?(?:stage|unstage|commit(?!\s+history\b)|push|pull|fetch|merge|rebase|reset|discard)\b|"
        r"\b(?:create|switch|checkout|delete)\s+(?:a\s+)?(?:git\s+)?branch\b",
        re.I,
    )
    _status = re.compile(
        r"\b(ho gaya kya|did you test|tested everything|kya hua|kitna hua|what remains|remaining work|"
        r"status of (?:my|the|this|that|your|our)\s+(?:running\s+)?(?:task|agent)|"
        r"(?:my|the|this|that|your|our)\s+(?:running\s+)?(?:task|agent)\s+(?:status|progress)|"
        r"(?:task|agent)\s+(?:status|progress)|"
        r"how is (?:my|the|this|that|your|our)\s+(?:running\s+)?(?:task|agent) progressing)\b",
        re.I,
    )
    _undo = re.compile(r"\b(undo|revert|roll back|wapas|pichla change hata|previous change remove)\b", re.I)
    _follow_up = re.compile(r"\b(continue|try again|fix the remaining|remaining errors|same changes|previous design|baaki|phir se|aage karo|implement karo|ab implement)\b", re.I)
    _ui_only = re.compile(r"\b(only ui|ui only|frontend only|sirf ui|sirf frontend|ui change|केवल यूआई)\b", re.I)
    _backend_only = re.compile(r"\b(backend only|only backend|sirf backend|केवल बैकएंड)\b", re.I)
    _no_backend = re.compile(r"\b(do not modify backend|don't change backend|leave backend unchanged|backend ko mat)\b", re.I)
    _read_only = re.compile(r"\b(only analyze|just analyze|read[- ]only|do not modify|don't modify|without changing files|explain only|explain .* before|first analyze|sirf analysis|pehle analysis|analysis karo|बिना बदले)\b", re.I)
    _correction = re.compile(r"\b(actually|not that|that's wrong|wrong file|i meant|nahi|nahin|galat|mera matlab|instead)\b", re.I)
    _bug = re.compile(r"\b(bug|debug|issue|problem|error|failed|failing|fails|not working|broken|exception|incorrect output|wrong output|kyu aa raha|kya problem)\b", re.I)
    _review = re.compile(r"\b(code review|review this|review the code|quality review|audit)\b", re.I)
    _refactor = re.compile(r"\b(refactor|clean up|simplify|restructure|reorganize|maintainability)\b", re.I)
    _test = re.compile(r"\b(test|tests|testing|pytest|unit test|coverage|verify|verification)\b", re.I)
    _docs = re.compile(r"\b(document|documentation|readme|comment|explain this api)\b", re.I)
    _plan = re.compile(r"\b(plan|planning|steps|approach|roadmap|how should we implement)\b", re.I)
    _analysis = re.compile(r"\b(analy[sz]e|architecture|codebase|repository|project understanding|keep .* unchanged|check|inspect|look at|tell me about)\b", re.I)
    _hinglish_question = re.compile(r"\b(ye code kya karta|isme kya problem|isko kyu|tune kyu|pehle analysis|samjha|samjhao|batao|kaise kaam|kya kar raha)\b", re.I)

    def __init__(self, gateway: ModelGateway | None = None):
        self.gateway = gateway

    async def classify(self, message: str, prior_messages: list[dict[str, str]] | None = None, *, use_model: bool = True, profile: str = "auto") -> IntentDecision:
        text = " ".join(message.strip().split())
        history = prior_messages or []
        language = self._language(text)
        scope = "frontend" if self._ui_only.search(text) or self._no_backend.search(text) else "backend" if self._backend_only.search(text) else "unspecified"
        read_only = bool(self._read_only.search(text))
        if self._chat.fullmatch(text):
            return IntentDecision(intent="chat", task_kind="general_conversation", reason="social acknowledgement", language=language, confidence=0.99)
        if self._cancel.fullmatch(text):
            return IntentDecision(intent="chat", task_kind="cancellation", reason="explicit cancellation control", control="cancel", language=language, confidence=0.99)
        if self._pause.fullmatch(text):
            return IntentDecision(intent="chat", task_kind="cancellation", reason="explicit pause control", control="pause", language=language, confidence=0.99)
        if self._continue.fullmatch(text):
            return IntentDecision(intent="small_edit", task_kind="follow_up", reason="explicit continuation control", control="continue", language=language, requires_context=True)
        if self._status.search(text):
            return IntentDecision(intent="question", task_kind="status_request", reason="explicit status request", control="status", language=language, read_only=True)
        if self._git_inspection.search(text) and not self._git_mutation.search(text):
            return IntentDecision(intent="question", task_kind="git_inspection", reason="read-only repository inspection", language=language, read_only=True, requires_context=True)
        if self._undo.search(text):
            return IntentDecision(intent="small_edit", task_kind="undo_request", reason="explicit undo request", control="undo", language=language, requires_context=True)
        if text.casefold() in {"wait", "prepare changes", "escape"}:
            return IntentDecision(intent="small_edit", task_kind="feature_implementation", reason="explicit work request", scope=scope, language=language, requires_context=True)
        correction = bool(self._correction.search(text))
        follow_up = bool(self._follow_up.search(text)) or (bool(history) and text.lower() in {"do it", "implement now", "fix it", "ab karo", "isko karo"})
        if correction:
            return IntentDecision(intent="small_edit" if self._edit.search(text) or scope != "unspecified" else "question", task_kind="user_correction", reason="user is correcting or narrowing the previous direction", control="follow_up" if history else "none", scope=scope, language=language, read_only=read_only, requires_context=bool(history))
        if follow_up:
            return IntentDecision(intent="small_edit", task_kind="follow_up", reason="follow-up to an existing task", control="follow_up", scope=scope, language=language, read_only=read_only, requires_context=True)
        if self._is_ambiguous(text):
            return IntentDecision(intent="ambiguous", task_kind="ambiguous", reason="the requested scope or operation is not specific enough", question="What should I change, and which file or files should it affect?", options=["Explain the change", "Edit the active file", "Edit named files"], scope=scope, language=language, read_only=read_only, confidence=0.45)
        if use_model and self.gateway and re.match(r"^(could|would|should|might)\b", text, re.I):
            return await self._model_classify(text, history, profile)
        task_kind = self._task_kind(text, read_only=read_only)
        if task_kind == "planning":
            return IntentDecision(intent="multi_step_task", task_kind=task_kind, reason="request asks for an explicit implementation plan", scope=scope, language=language, read_only=True, requires_context=True)
        documentation_action = task_kind == "documentation" and not self._question.match(text) and not read_only
        if read_only:
            return IntentDecision(intent="question", task_kind=task_kind, reason="read-only constraint takes priority over an implementation verb", scope=scope, language=language, read_only=True, requires_context=task_kind != "question")
        testing_action = task_kind == "testing" and bool(re.search(r"\b(run|add|write|create|generate)\b", text, re.I))
        if task_kind in {"project_analysis", "bug_investigation", "code_review", "status_request"} or (task_kind == "testing" and not testing_action) or self._question.match(text) or self._hinglish_question.search(text):
            return IntentDecision(intent="question", task_kind=task_kind, reason="request asks for explanation, evidence or review", scope=scope, language=language, read_only=True if task_kind != "documentation" else read_only, requires_context=task_kind != "question")
        if self._multi.search(text):
            return IntentDecision(intent="multi_step_task", task_kind=task_kind, reason="request spans multiple implementation steps", scope=scope, language=language, read_only=read_only, requires_context=True)
        if self._edit.search(text) or documentation_action or task_kind in {"feature_implementation", "bug_fixing", "refactoring"} or testing_action:
            return IntentDecision(intent="small_edit", task_kind=task_kind, reason="request names a concrete change", scope=scope, language=language, read_only=read_only, requires_context=task_kind in {"bug_fixing", "feature_implementation", "refactoring"})
        if use_model and self.gateway:
            return await self._model_classify(text, history, profile)
        return IntentDecision(intent="ambiguous", task_kind="ambiguous", reason="intent could not be determined without guessing", question="Would you like an explanation, a plan, or an approved code edit?", options=["Explain", "Plan", "Edit"], language=language, confidence=0.35)

    @classmethod
    def _task_kind(cls, text: str, *, read_only: bool) -> TaskKind:
        if cls._review.search(text):
            return "code_review"
        if cls._analysis.search(text):
            return "project_analysis"
        if cls._bug.search(text):
            return "bug_investigation" if read_only or not cls._edit.search(text) else "bug_fixing"
        if cls._refactor.search(text):
            return "refactoring"
        if cls._test.search(text):
            return "testing"
        if cls._docs.search(text):
            return "documentation"
        if cls._plan.search(text):
            return "planning"
        if cls._edit.search(text):
            return "feature_implementation"
        if cls._question.search(text) or cls._hinglish_question.search(text):
            return "project_analysis" if any(marker in text.lower() for marker in ("project", "codebase", "repository", "project kaise", "code kya")) else "question"
        return "question"

    @classmethod
    def _language(cls, text: str) -> Literal["english", "hindi", "hinglish", "other"]:
        devanagari = sum("\u0900" <= char <= "\u097f" for char in text)
        hindi_markers = re.findall(r"\b(ye|yeh|isme|isko|kya|kaise|kyu|kyun|batao|bhai|sirf|pehle|hua|aaya|nahi|nahin|badlo|hatao|aur|me|mein|banao|karo|jodo|chahiye)\b", text, re.I)
        if devanagari:
            return "hindi"
        if hindi_markers and re.search(r"[a-zA-Z]", text):
            return "hinglish"
        return "english"

    @classmethod
    def _is_ambiguous(cls, text: str) -> bool:
        lowered = text.lower()
        if any(marker in lowered for marker in ("delete everything", "delete all", "remove everything", "delete files", ".env", "credential", "private key")):
            return True
        return bool(re.search(r"\b(make|do|change|modify|update)\s+(some|a few|it|this)\b", lowered) or re.search(r"\b(kuch|thoda|thodi)\b.*\b(badal|change|modify|kar|do)\b", lowered))

    async def _model_classify(self, text: str, prior_messages: list[dict[str, str]], profile: str) -> IntentDecision:
        messages = [{"role": "system", "content": "Classify without tools. Return JSON with intent, task_kind, reason, question, options, control, scope, language, read_only, confidence and requires_context. intent must be chat, question, small_edit, multi_step_task or ambiguous. Never claim changes or test results."}, *[{"role": item.get("role", "user"), "content": redact_secrets(item.get("content", ""))[:2_000]} for item in prior_messages[-6:]], {"role": "user", "content": redact_secrets(text)}]
        try:
            response = await self.gateway.complete(messages, profile=profile, response_format={"type": "json_object"}, allow_fallback=True)
            raw: Any = response.structured_data
            if raw is None:
                raw_text = response.content.strip()
                if raw_text.startswith("```"):
                    raw_text = "\n".join(raw_text.splitlines()[1:-1]).strip()
                raw = json.loads(raw_text)
            decision = IntentDecision.model_validate(raw)
            if decision.intent == "ambiguous" and not decision.question:
                decision.question = "Would you like an explanation, a plan, or an approved code edit?"
            return decision
        except Exception:
            return IntentDecision(intent="ambiguous", task_kind="ambiguous", reason="classification failed safely; clarification is required", question="Would you like an explanation, a plan, or an approved code edit?", options=["Explain", "Plan", "Edit"], confidence=0.2)
