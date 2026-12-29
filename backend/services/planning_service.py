"""Durable, read-only Agent Mode planning for Phase 1.4A.

This service deliberately stops at a reviewed plan.  It has no write-capable
filesystem or command execution path; Phase 1.4B will own execution separately.
"""

from __future__ import annotations

import hashlib
import asyncio
import json
import os
import re
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.agents.development.router import IntentDecision, IntentRouter
from backend.agents.development.schemas import (
    AgentPlan,
    PlanningCreateRequest,
    PlanningDecisionRequest,
    PlanningModifyRequest,
    PlanningStep,
    PlanRevision,
)
from backend.core.exceptions import FrameworkError
from backend.services.agent_loop import AgentLoop
from backend.services.context_service import ContextService
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class PlanningError(FrameworkError):
    """A safe, user-actionable planning error."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _canonical(plan: AgentPlan) -> str:
    data = plan.model_dump(mode="json")
    data.pop("content_hash", None)
    data.pop("approval", None)
    data.pop("revisions", None)
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _hash_plan(plan: AgentPlan) -> str:
    return hashlib.sha256(_canonical(plan).encode("utf-8")).hexdigest()


class PlanningStore:
    """Small SQLite store with atomic plan replacement and no source content."""

    def __init__(self, path: str | Path | None = None):
        if path is None:
            preferred = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "plans.sqlite3"
            try:
                preferred.parent.mkdir(parents=True, exist_ok=True)
                probe = preferred.parent / ".plans-write-test"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
            except (OSError, PermissionError):
                preferred = Path(tempfile.gettempdir()) / "Mantis" / "plans.sqlite3"
                preferred.parent.mkdir(parents=True, exist_ok=True)
            path = preferred
        self.path = str(path)
        self._memory = self.path == ":memory:"
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False) if self._memory else None
        if not self._memory:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        if self._connection is not None:
            return self._connection
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._lock:
            connection = self._connect()
            connection.execute("PRAGMA busy_timeout=10000")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS agent_plans (
                    plan_id TEXT PRIMARY KEY,
                    workspace_id TEXT,
                    conversation_id TEXT,
                    updated_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                )"""
            )
            connection.commit()
            if self._connection is None:
                connection.close()

    def save(self, plan: AgentPlan) -> AgentPlan:
        payload = plan.model_dump_json()
        with self._lock:
            connection = self._connect()
            connection.execute(
                "INSERT INTO agent_plans(plan_id, workspace_id, conversation_id, updated_at, payload) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(plan_id) DO UPDATE SET workspace_id=excluded.workspace_id, conversation_id=excluded.conversation_id, updated_at=excluded.updated_at, payload=excluded.payload",
                (plan.plan_id, plan.workspace_id, plan.conversation_id, plan.updated_at.isoformat(), payload),
            )
            connection.commit()
            if self._connection is None:
                connection.close()
        return plan

    def get(self, plan_id: str) -> AgentPlan | None:
        with self._lock:
            connection = self._connect()
            row = connection.execute("SELECT payload FROM agent_plans WHERE plan_id = ?", (plan_id,)).fetchone()
            if self._connection is None:
                connection.close()
        return AgentPlan.model_validate_json(row[0]) if row else None

    def list(self, workspace_id: str | None = None, conversation_id: str | None = None) -> list[AgentPlan]:
        clauses: list[str] = []
        values: list[str] = []
        if workspace_id is not None:
            clauses.append("workspace_id = ?")
            values.append(workspace_id)
        if conversation_id is not None:
            clauses.append("conversation_id = ?")
            values.append(conversation_id)
        query = "SELECT payload FROM agent_plans" + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY updated_at DESC LIMIT 100"
        with self._lock:
            connection = self._connect()
            rows = connection.execute(query, values).fetchall()
            if self._connection is None:
                connection.close()
        return [AgentPlan.model_validate_json(row[0]) for row in rows]

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None


class PlanningService:
    def __init__(
        self,
        workspace_service: WorkspaceService,
        context_service: ContextService,
        intent_router: IntentRouter,
        loop: AgentLoop,
        conversation_service: Any,
        store: PlanningStore,
    ):
        self.workspace_service = workspace_service
        self.context_service = context_service
        self.intent_router = intent_router
        self.loop = loop
        self.conversation_service = conversation_service
        self.store = store

    def _validate_workspace(self, workspace_id: str | None) -> None:
        if not workspace_id:
            return
        self.workspace_service.root_for(workspace_id)
        if not self.workspace_service.is_trusted(workspace_id):
            raise PlanningError("Trust this workspace before creating an Agent plan.", code="workspace_trust_required")

    def _validate_conversation(self, conversation_id: str | None, workspace_id: str | None) -> list[dict[str, str]]:
        if not conversation_id:
            return []
        try:
            conversation = self.conversation_service.get(conversation_id)
        except KeyError as exc:
            raise PlanningError("Conversation was not found.", code="unknown_conversation") from exc
        if conversation.workspace_id != workspace_id:
            raise PlanningError("Conversation belongs to a different workspace.", code="conversation_workspace_mismatch")
        return [{"role": item.role, "content": item.content} for item in conversation.messages[-8:]]

    @staticmethod
    def _constraints(text: str, decision: IntentDecision) -> list[str]:
        constraints: list[str] = []
        lowered = text.casefold()
        if decision.scope == "frontend" or "backend ko mat" in lowered or "do not modify backend" in lowered:
            constraints.append("Limit the plan to frontend/UI files; do not modify backend code.")
        elif decision.scope == "backend":
            constraints.append("Limit the plan to backend/API files unless the user explicitly expands scope.")
        if decision.read_only or any(marker in lowered for marker in ("only analyze", "sirf analysis", "read-only", "do not modify")):
            constraints.append("Planning is read-only; no files, commands, dependencies, or Git state may change.")
        if any(marker in lowered for marker in ("test", "tests", "validation", "verify", "verification", "testing")):
            constraints.append("Include verification or test coverage in the plan.")
        if not constraints:
            constraints.append("No file or command operation is authorized in Phase 1.4A.")
        return constraints

    @staticmethod
    def _explicit_paths(text: str) -> list[str]:
        candidates = []
        for token in text.replace("`", " ").replace("\\", "/").split():
            clean = token.strip(".,:;()[]{}\"")
            if clean.casefold() == "readme":
                clean = "README.md"
            if "/" in clean or "." in Path(clean).name:
                if len(clean) < 260 and not clean.startswith(("http:", "https:")):
                    candidates.append(clean.lstrip("./"))
        return list(dict.fromkeys(candidates))[:30]

    @staticmethod
    def _normalized_path(path: str) -> str:
        """Return the workspace-relative form used for path comparisons.

        Natural-language requests often contain slash-separated concepts such
        as ``website/app``.  Those tokens are only valid evidence when they
        match an actual discovered workspace file.  Keeping comparison logic
        in one place also handles the Windows slash form consistently.
        """
        return path.replace("\\", "/").lstrip("./")

    @classmethod
    def _existing_explicit_paths(cls, explicit: list[str], existing: list[str]) -> list[str]:
        existing_by_normalized = {
            cls._normalized_path(path): path
            for path in existing
        }
        return list(dict.fromkeys(
            existing_by_normalized[cls._normalized_path(path)]
            for path in explicit
            if cls._normalized_path(path) in existing_by_normalized
        ))

    @staticmethod
    def _new_file_candidates(explicit: list[str], existing: list[str]) -> list[str]:
        """Keep only explicit-looking *files* as proposed new files.

        A slash-only token without an extension is frequently prose (for
        example, ``website/app``).  It must not become a fake file evidence
        entry.  Real new files such as ``src/login.tsx`` remain proposed.
        """
        existing_normalized = {
            PlanningService._normalized_path(path)
            for path in existing
        }
        candidates: list[str] = []
        for path in explicit:
            normalized = PlanningService._normalized_path(path)
            if normalized in existing_normalized:
                continue
            if "." not in Path(normalized).name:
                continue
            candidates.append(normalized)
        return list(dict.fromkeys(candidates))

    @staticmethod
    def _steps(request: str, decision: IntentDecision, existing: list[str], explicit: list[str], proposed: list[str]) -> list[PlanningStep]:
        evidence_paths = list(dict.fromkeys([*existing[:12], *explicit]))
        steps = [PlanningStep(order=1, title="Confirm scope and constraints", description="Translate the request into an explicit objective, boundaries, assumptions, and acceptance criteria before any implementation work.", expected_result="A reviewable scope with no hidden backend, file, or command expansion.", file_paths=evidence_paths[:6], proposed_operation="review", risk="low")]
        if existing or explicit:
            steps.append(PlanningStep(order=2, title="Inspect the relevant project structure", description="Review only the identified files, symbols, project rules, and existing conventions needed for this request.", expected_result="Relevant existing files and dependencies are confirmed; no invented files are treated as existing.", file_paths=evidence_paths[:12], proposed_operation="inspect", risk="low", dependencies=[steps[0].step_id]))
        else:
            steps.append(PlanningStep(order=2, title="Define the target structure", description="For the empty or unspecified project, establish the smallest proposed file structure needed to satisfy the request without assuming a framework.", expected_result="Proposed files are explicitly marked as new and require review.", file_paths=[], proposed_operation="review", risk="medium", dependencies=[steps[0].step_id]))
        lowered = request.casefold()
        objective = decision.task_kind.replace("_", " ")
        large_project_request = bool(re.search(r"\b(multi[- ]file|project|application|app|website|site)\b", lowered)) and bool(re.search(r"\b(create|build|scaffold|make|generate)\b", lowered))
        operation = "modify" if decision.intent == "multi_step_task" and large_project_request else "test" if decision.task_kind == "testing" else "document" if decision.task_kind == "documentation" else "modify"
        tool_id = None
        for markers, candidate in (
            (("typecheck", "type check", "tsc"), "typescript_typecheck"),
            (("production build", "npm run build", "build the project"), "production_build"),
            (("compileall", "python compilation", "compile python"), "python_compile"),
            (("pip check", "dependency check", "check dependencies"), "dependency_check"),
            (("git diff",), "git_diff"),
            (("git status",), "git_status"),
            (("run tests", "run the tests", "execute tests", "tests chalao", "test chalao", "tests run", "test run"), "project_tests"),
        ):
            if any(marker in lowered for marker in markers):
                tool_id = candidate
                break
        tool_arguments: dict[str, Any] = {}
        python_files = [path for path in explicit if path.lower().endswith(".py")]
        if tool_id is None and decision.reason == "request asks to execute a command" and len(python_files) == 1:
            tool_id = "run_python_file"
            tool_arguments = {"path": python_files[0]}
        batch_paths = [proposed[index:index + 3] for index in range(0, len(proposed), 3)] or [explicit[:3]]
        for batch_index, batch in enumerate(batch_paths, start=1):
            batch_label = f" batch {batch_index}/{len(batch_paths)}" if len(batch_paths) > 1 else ""
            batch_files = ", ".join(batch) if batch else "the smallest next set of files"
            description = (
                f"Prepare only{batch_label} these workspace-relative files: {batch_files}. "
                f"Do not include files from another batch. Break the requested work into the smallest implementation units for: {request.strip()[:500]}"
            )
            # Every implementation batch is a file proposal. Verification is
            # the only place where a test/build command may be requested.
            steps.append(PlanningStep(order=len(steps) + 1, title=f"Prepare the {objective}{batch_label}", description=description, expected_result="A concrete, dependency-ordered implementation batch ready for a later approved execution phase.", file_paths=batch, proposed_operation=operation, risk="medium", dependencies=[steps[-1].step_id]))
        steps.append(PlanningStep(order=len(steps) + 1, title="Define verification", description="Specify focused tests, checks, and acceptance evidence for the requested behavior, including error paths where relevant.", expected_result="A bounded verification checklist tied to the planned changes.", file_paths=evidence_paths[:8], proposed_operation="command" if tool_id else "verify", risk="low", dependencies=[steps[-1].step_id], tool_id=tool_id, tool_arguments=tool_arguments))
        return steps

    @staticmethod
    def _validate_steps(steps: list[PlanningStep]) -> None:
        ids = {step.step_id for step in steps}
        if len(ids) != len(steps):
            raise PlanningError("Plan contains duplicate step identifiers.", code="invalid_plan_dependencies")
        graph = {step.step_id: step.dependencies for step in steps}
        for step in steps:
            missing = [item for item in step.dependencies if item not in ids or item == step.step_id]
            if missing:
                raise PlanningError("Plan contains an invalid step dependency.", code="invalid_plan_dependencies")
        visiting: set[str] = set()
        visited: set[str] = set()
        def visit(node: str) -> None:
            if node in visiting:
                raise PlanningError("Plan contains circular step dependencies.", code="circular_plan_dependency")
            if node in visited:
                return
            visiting.add(node)
            for dependency in graph[node]:
                visit(dependency)
            visiting.remove(node)
            visited.add(node)
        for node in graph:
            visit(node)

    @staticmethod
    def _snapshot(workspace_id: str | None, paths: list[str], service: WorkspaceService) -> dict[str, str | None]:
        if not workspace_id:
            return {}
        snapshot: dict[str, str | None] = {}
        for path in paths[:20]:
            try:
                content, _ = service.read_file(workspace_id, path)
                snapshot[path] = hashlib.sha256(content.encode("utf-8")).hexdigest()
            except Exception:
                snapshot[path] = None
        return snapshot

    def _mark_stale(self, plan: AgentPlan) -> AgentPlan:
        if plan.status in {"APPROVED_PENDING_EXECUTION", "REJECTED", "CANCELLED", "FAILED", "STALE"} or not plan.project_snapshot:
            return plan
        current = self._snapshot(plan.workspace_id, list(plan.project_snapshot), self.workspace_service)
        if current != plan.project_snapshot:
            plan.status = "STALE"
            plan.updated_at = _now()
            self.store.save(plan)
        return plan

    async def create(self, payload: PlanningCreateRequest) -> AgentPlan:
        self._validate_workspace(payload.workspace_id)
        history = self._validate_conversation(payload.conversation_id, payload.workspace_id)
        decision = await self.intent_router.classify(payload.request, history, use_model=False, profile=payload.model_profile)
        if decision.intent == "ambiguous":
            lowered = payload.request.casefold()
            clear_target = len(payload.request.split()) >= 2 and any(marker in lowered for marker in (
                "dashboard", "ui", "frontend", "backend", "api", "database", "login", "registration", "calculator",
                "performance", "refactor", "test", "bug", "validation", "feature", "review", "project", "सिर्फ", "जोड़", "बना", "करो",
            ))
            if clear_target:
                decision = decision.model_copy(update={"intent": "multi_step_task", "task_kind": "feature_implementation", "requires_context": True})
        if decision.intent == "ambiguous":
            now = _now()
            plan = AgentPlan(plan_id=uuid4().hex, task_id=payload.task_id, workspace_id=payload.workspace_id, conversation_id=payload.conversation_id, original_request=payload.request, objective="Clarification required", status="NEEDS_CLARIFICATION", created_at=now, updated_at=now, clarification_question=decision.question, clarification_options=decision.options, language=decision.language, constraints=self._constraints(payload.request, decision))
            plan.content_hash = _hash_plan(plan)
            return self.store.save(plan)
        context = ""
        context_files: list[str] = []
        existing: list[str] = []
        evidence: list[dict[str, Any]] = []
        workspace_path: str | None = None
        if payload.workspace_id:
            workspace_path = str(self.workspace_service.root_for(payload.workspace_id))
            context, context_files = await asyncio.to_thread(
                self.context_service.build_context,
                payload.workspace_id,
                current_file=payload.current_file,
                current_content=payload.current_content,
                selection=payload.selection,
                context_refs=payload.context_refs,
                terminal_output=payload.terminal_output,
                query=payload.request,
                session_id=payload.conversation_id or payload.task_id,
            )
            files, discovery = await asyncio.to_thread(self.workspace_service.list_files_with_metadata, payload.workspace_id, max_files=120, max_duration_seconds=0.2, max_total_bytes=5_000_000)
            existing = [item.path for item in files if item.kind == "file"]
            evidence = [{"type": "existing_file", "path": path, "reason": "bounded workspace discovery"} for path in context_files if path in existing]
            evidence.append({"type": "project", "detail": "bounded workspace discovery", "complete": bool(discovery.get("complete", True))})
        explicit = self._explicit_paths(payload.request)
        if payload.workspace_id:
            loop_result = await self.loop.run(task_id=payload.task_id, session_id=payload.conversation_id or payload.task_id, workspace_id=payload.workspace_id, task=f"Planning only. Do not edit files, run commands, or create files. Analyse and explain an implementation plan for: {payload.request}", context=context, progress=["Analysing request", "Searching relevant files", "Preparing implementation plan"], is_cancelled=lambda: False, initial_messages=history, allow_edits=False, profile=payload.model_profile, allow_fallback=payload.model_profile.strip().lower() == "auto")
        else:
            loop_result = type("PlanningResult", (), {"summary": "No workspace is registered; the plan is based on the request only.", "usage": {}})()
        now = _now()
        existing_explicit = self._existing_explicit_paths(explicit, existing)
        proposed = self._new_file_candidates(explicit, existing)
        # Only discovered existing files may be attached as execution context.
        # A prose target such as "website/app" is not a file reference and is
        # therefore left for the implementation step to interpret.
        steps = self._steps(payload.request, decision, context_files, existing_explicit, proposed)
        self._validate_steps(steps)
        plan = AgentPlan(plan_id=uuid4().hex, task_id=payload.task_id, workspace_id=payload.workspace_id, workspace_path=workspace_path, conversation_id=payload.conversation_id, original_request=payload.request, objective=payload.request.strip(), scope=decision.scope, constraints=self._constraints(payload.request, decision), assumptions=["Only authorized, read-only project evidence was used.", "No file mutation or terminal execution is authorized in this phase."], relevant_project_evidence=evidence, existing_files=existing[:50], proposed_files=proposed, steps=steps, status="AWAITING_APPROVAL", created_at=now, updated_at=now, analysis_summary=loop_result.summary[:20_000], language=decision.language, usage=loop_result.usage or {}, context_files_used=context_files, project_snapshot=self._snapshot(payload.workspace_id, context_files, self.workspace_service))
        plan.content_hash = _hash_plan(plan)
        return self.store.save(plan)

    def get(self, plan_id: str) -> AgentPlan:
        plan = self.store.get(plan_id)
        if plan is None:
            raise PlanningError("Plan was not found.", code="unknown_plan")
        return self._mark_stale(plan)

    def list(self, workspace_id: str | None, conversation_id: str | None) -> list[AgentPlan]:
        self._validate_workspace(workspace_id)
        plans = self.store.list(workspace_id, conversation_id)
        if not plans and workspace_id:
            # Workspace IDs are intentionally process-local. Rebind durable
            # plans by their authorized root after a backend restart instead
            # of losing the user's planning history.
            root = str(self.workspace_service.root_for(workspace_id).resolve())
            for candidate in self.store.list(None, conversation_id):
                if candidate.workspace_path and str(Path(candidate.workspace_path).resolve()) == root:
                    candidate.workspace_id = workspace_id
                    self.store.save(candidate)
                    plans.append(candidate)
        return [self._mark_stale(plan) for plan in plans]

    def modify(self, plan_id: str, payload: PlanningModifyRequest) -> AgentPlan:
        plan = self.get(plan_id)
        if payload.workspace_id != plan.workspace_id or payload.conversation_id != plan.conversation_id:
            raise PlanningError("Plan scope does not match the requested workspace or conversation.", code="plan_scope_mismatch")
        if payload.expected_revision != plan.revision:
            raise PlanningError("This plan revision is stale; reload it before modifying.", code="stale_plan_revision")
        if plan.status in {"REJECTED", "CANCELLED", "FAILED"}:
            raise PlanningError("This plan is no longer editable.", code="plan_not_editable")
        steps = list(plan.steps)
        if payload.operation == "add_step":
            if not payload.title or not payload.description:
                raise PlanningError("Adding a step requires a title and description.", code="invalid_plan_step")
            steps.append(PlanningStep(order=len(steps) + 1, title=payload.title, description=payload.description, proposed_operation="review", risk="medium"))
        elif payload.operation in {"remove_step", "update_step", "reorder"}:
            step = next((item for item in steps if item.step_id == payload.step_id), None)
            if step is None:
                raise PlanningError("Plan step was not found.", code="unknown_plan_step")
            if payload.operation == "remove_step":
                if any(step.step_id in other.dependencies for other in steps if other.step_id != step.step_id):
                    raise PlanningError("This step is required by another step and cannot be removed yet.", code="dependent_plan_step")
                steps = [item for item in steps if item.step_id != step.step_id]
            elif payload.operation == "update_step":
                if payload.title is not None: step.title = payload.title
                if payload.description is not None: step.description = payload.description
                if payload.instruction: step.description = payload.instruction
            else:
                if payload.order is None: raise PlanningError("Reordering a step requires an order.", code="invalid_plan_step")
                step.order = payload.order
        elif payload.operation == "modify":
            if not payload.instruction.strip():
                raise PlanningError("Describe the change you want in the plan.", code="invalid_plan_revision")
            steps.append(PlanningStep(order=len(steps) + 1, title="Apply follow-up instruction", description=payload.instruction.strip(), expected_result="The requested follow-up is represented explicitly for review.", proposed_operation="review", risk="medium"))
        for index, step in enumerate(sorted(steps, key=lambda item: (item.order, item.step_id)), start=1):
            step.order = index
        self._validate_steps(steps)
        plan.steps = steps
        plan.revision += 1
        plan.status = "REVISION_REQUESTED"
        plan.approval = {}
        plan.updated_at = _now()
        plan.content_hash = _hash_plan(plan)
        plan.revisions.append(PlanRevision(revision=plan.revision, changed_at=plan.updated_at, change_summary=payload.instruction or payload.operation, content_hash=plan.content_hash))
        return self.store.save(plan)

    def _decision(self, plan_id: str, payload: PlanningDecisionRequest, target: str) -> AgentPlan:
        plan = self.get(plan_id)
        if payload.workspace_id != plan.workspace_id or payload.conversation_id != plan.conversation_id:
            raise PlanningError("Plan scope does not match the requested workspace or conversation.", code="plan_scope_mismatch")
        if plan.revision != payload.revision or plan.content_hash != payload.content_hash:
            raise PlanningError("The reviewed plan is stale; refresh and review the latest revision.", code="stale_plan_approval")
        if target == "APPROVED_PENDING_EXECUTION" and plan.status not in {"AWAITING_APPROVAL", "REVISION_REQUESTED"}:
            raise PlanningError("Only a pending plan can be approved.", code="plan_not_awaiting_approval")
        if target in {"REJECTED", "CANCELLED"} and plan.status in {"REJECTED", "CANCELLED"}:
            raise PlanningError("This plan decision was already recorded.", code="duplicate_plan_decision")
        plan.status = target  # type: ignore[assignment]
        plan.approval = {"plan_id": plan.plan_id, "revision": plan.revision, "content_hash": plan.content_hash, "workspace_id": plan.workspace_id, "conversation_id": plan.conversation_id, "recorded_at": _now().isoformat(), "execution_authorized": False}
        plan.updated_at = _now()
        return self.store.save(plan)

    def approve(self, plan_id: str, payload: PlanningDecisionRequest) -> AgentPlan:
        return self._decision(plan_id, payload, "APPROVED_PENDING_EXECUTION")

    def reject(self, plan_id: str, payload: PlanningDecisionRequest) -> AgentPlan:
        return self._decision(plan_id, payload, "REJECTED")

    def cancel(self, plan_id: str, payload: PlanningDecisionRequest) -> AgentPlan:
        return self._decision(plan_id, payload, "CANCELLED")

    def close(self) -> None:
        self.store.close()
