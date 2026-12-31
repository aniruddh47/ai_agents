"""Agent Mode service: runs the model-driven tool loop in the background.

The HTTP request returns immediately with status "running". The UI polls
GET /agent/{task_id} to show live progress, then approves the staged changes
through the existing approve endpoint.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from backend.agents.development.router import IntentDecision, IntentRouter
from backend.agents.development.schemas import AgentCommand, AgentCommandResult, AgentTaskResponse, ChangeSet, MemoryProposal
from backend.agents.development.config import MAX_CONTEXT_CHARS, MODEL_PROFILE
from backend.core.exceptions import FrameworkError
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop
from backend.services.agent_task_store import AgentTaskStore
from backend.services.agent_supervisor import AgentWorkerSupervisor
from backend.services.code_index_service import CodeIndexService
from backend.services.edit_service import EditService
from backend.services.memory_service import MemoryService
from backend.services.workspace_service import WorkspaceService
from backend.services.run_store import RunStore
from backend.services.run_workspace import RunWorkspaceManager
from backend.tools.repository import RepositoryTools
from backend.services.error_policy import error_metadata
from backend.services.debugging_service import DebuggingEngine
from backend.services.tool_output_compression import compact_tool_output
from backend.services.agent_result_handler import AgentResultHandler


class AgentService:
    def __init__(
        self,
        gateway: ModelGateway,
        workspace_service: WorkspaceService,
        edit_service: EditService,
        git_service: Any | None = None,
        task_store: AgentTaskStore | None = None,
        run_store: RunStore | None = None,
        *,
        worker_mode: bool = False,
        run_workspace_manager: RunWorkspaceManager | None = None,
        code_index: CodeIndexService | None = None,
        memory_service: MemoryService | None = None,
    ):
        self.gateway = gateway
        self.workspace_service = workspace_service
        self.edit_service = edit_service
        self.tools = RepositoryTools(workspace_service)
        self.run_store = run_store or RunStore()
        self.loop = AgentLoop(gateway, workspace_service, edit_service, git_service=git_service, code_index=code_index, run_store=self.run_store)
        self.memory_service = memory_service
        self.router = IntentRouter(gateway)
        self.task_store = task_store or AgentTaskStore()
        self.worker_mode = worker_mode
        self.supervisor = AgentWorkerSupervisor(self.run_store, enabled=worker_mode)
        self.run_workspace_manager = run_workspace_manager or RunWorkspaceManager(self.run_store.db_path.parent / "runs")
        self.code_index = code_index
        self.memory_service = memory_service
        self.debugging = DebuggingEngine()
        self.result_handler = AgentResultHandler()
        # Kept compatible with the approve route: it reads status, workspace_id,
        # change_set, plan and progress from these state dicts.
        self.tasks: dict[str, dict[str, Any]] = {}
        self.cancelled: set[str] = set()
        self._background: set[asyncio.Task] = set()
        self._restore_tasks()

    def _restore_tasks(self) -> None:
        for record in self.task_store.list():
            task_id = record["task_id"]
            raw = record["state"]
            workspace_root = record["workspace_root"]
            try:
                workspace_id, _ = self.workspace_service.open_workspace(workspace_root)
            except Exception:
                raw["status"] = "failed"
                raw["error"] = "The task workspace is unavailable after backend restart."
                raw["progress"] = [*raw.get("progress", []), "Workspace unavailable"]
                workspace_id = ""
            raw["workspace_id"] = workspace_id
            raw["workspace_root"] = workspace_root
            raw["change_set"] = self._restore_change_set(raw.get("change_set"))
            raw["pending_command"] = AgentCommand.model_validate(raw["pending_command"]) if raw.get("pending_command") else None
            raw["command_result"] = AgentCommandResult.model_validate(raw["command_result"]) if raw.get("command_result") else None
            raw["memory_proposals"] = [MemoryProposal.model_validate(item) for item in raw.get("memory_proposals", [])]
            self.tasks[task_id] = raw
            if raw.get("status") == "failed":
                self._persist(task_id)

    @staticmethod
    def _restore_change_set(raw: dict[str, Any] | None) -> ChangeSet | None:
        return ChangeSet.model_validate(raw) if raw else None

    def _persist(self, task_id: str) -> None:
        state = self.tasks.get(task_id)
        if not state:
            return
        # The API reads durable state on every poll. Keep the run journal in
        # sync with the task store for every terminal or approval transition;
        # otherwise polling can restore the initial ``running`` snapshot.
        self.run_store.save_state(state, phase=str(state.get("phase", "")))
        status = state.get("status", "failed")
        if status == "running":
            self.task_store.delete(task_id)
            return
        workspace_root = state.get("workspace_root")
        if not workspace_root:
            try:
                workspace_root = str(self.workspace_service.root_for(state["workspace_id"]).resolve())
            except Exception:
                return
        serializable = dict(state)
        serializable["workspace_root"] = workspace_root
        if serializable.get("change_set"):
            serializable["change_set"] = serializable["change_set"].model_dump(mode="json")
        if serializable.get("pending_command"):
            serializable["pending_command"] = serializable["pending_command"].model_dump(mode="json")
        if serializable.get("command_result"):
            serializable["command_result"] = serializable["command_result"].model_dump(mode="json")
        serializable["memory_proposals"] = [item.model_dump(mode="json") for item in serializable.get("memory_proposals", [])]
        self.task_store.save(task_id, workspace_root, status, serializable)

    def persist(self, task_id: str) -> None:
        self._persist(task_id)

    def _max_token_budget(self) -> int:
        settings = getattr(self.gateway, "settings", None)
        return int(getattr(settings, "agent_max_token_budget", 100_000))

    def _load_tasks(self) -> None:
        stored = {str(raw.get("task_id")): raw for raw in self.task_store.load_all()}
        for raw in self.run_store.list_runs():
            stored.setdefault(str(raw.get("task_id")), raw)
        for raw in stored.values():
            hydrated = self._hydrate(raw)
            if hydrated is not None:
                self.tasks[str(hydrated["task_id"])] = hydrated

    @staticmethod
    def _hydrate(raw: dict[str, Any]) -> dict[str, Any] | None:
        try:
            value = dict(raw)
            if value.get("change_set"):
                from backend.agents.development.schemas import ChangeSet
                value["change_set"] = ChangeSet.model_validate(value["change_set"])
            if value.get("pending_command"):
                value["pending_command"] = AgentCommand.model_validate(value["pending_command"])
            if value.get("command_result"):
                value["command_result"] = AgentCommandResult.model_validate(value["command_result"])
            return value
        except (KeyError, TypeError, ValueError):
            return None

    def _refresh_from_run_store(self, task_id: str) -> None:
        persisted = self.run_store.get_state(task_id)
        if not persisted:
            return
        hydrated = self._hydrate(persisted)
        if hydrated is not None:
            self.tasks[task_id] = hydrated

    def _save(self, task_id: str) -> None:
        state = self.tasks.get(task_id)
        if state is not None:
            self.run_store.save_state(state, phase=str(state.get("phase", "")))
            self._persist(task_id)

    async def start(self, task_id: str, workspace_id: str, task: str, context: str, decision: IntentDecision | None = None, model_profile: str = MODEL_PROFILE, conversation_id: str | None = None, intake: dict[str, Any] | None = None, conversation_history: list[dict[str, str]] | None = None, context_metadata: dict[str, Any] | None = None, allow_model_fallback: bool | None = None) -> AgentTaskResponse:
        existing = self.tasks.get(task_id)
        if existing and existing.get("status") != "running":
            return self._response(task_id)

        source_root = self.workspace_service.root_for(workspace_id)
        intake = intake or {}
        run_workspace = self.run_workspace_manager.prepare(task_id, source_root, base_ref=intake.get("base_branch"))
        brief = self.run_workspace_manager.repo_brief(run_workspace.path)
        state: dict[str, Any] = {
            "task_id": task_id,
            "workspace_id": workspace_id,
            "task": task,
            "objective": task,
            "user_constraints": list(intake.get("allowed_scope", [])) + list(intake.get("acceptance_criteria", [])),
            "current_step": "Understanding request",
            "completed_steps": [],
            "pending_steps": [],
            "relevant_files": list((context_metadata or {}).get("files", [])),
            "modified_files": [],
            "dependencies": list((context_metadata or {}).get("dependencies", [])),
            "errors_encountered": [],
            "previous_attempts": 0,
            "remaining_blockers": [],
            "context": context,
            "conversation_id": conversation_id,
            "conversation_history": list(conversation_history or []),
            "workspace_path": str(self.workspace_service.root_for(workspace_id)),
            "run_workspace_path": str(run_workspace.path),
            "worktree_path": str(run_workspace.path),
            "code_index_db_path": (
                str(Path(getattr(self.code_index, "db_path")).with_name(
                    f"{Path(getattr(self.code_index, 'db_path')).stem}-{task_id}-run.sqlite3"
                )) if getattr(self.code_index, "db_path", None) else None
            ),
            "base_ref": run_workspace.base_ref,
            "repo_brief": brief,
            "intake": intake,
            "acceptance_record": [
                {"criterion": str(item), "status": "needs_manual_verification", "evidence": "No approved verification command has run yet."}
                for item in intake.get("acceptance_criteria", [])
            ],
            "progress": ["Understanding request", "Validating workspace"],
            "status": "running",
            "plan": "",
            "model_profile": model_profile,
            "allow_model_fallback": (model_profile.strip().lower() == "auto") if allow_model_fallback is None else bool(allow_model_fallback),
            "routing_metadata": dict((context_metadata or {}).get("routing", {})),
            "budgets": {
                "max_steps": 30,
                "max_wall_time_seconds": 300,
                "max_tokens": self._max_token_budget(),
                "max_tool_calls": 30,
                "max_repeated_failures": 2,
            },
            "context_files_used": list((context_metadata or {}).get("files", [])),
            "memory_used": int((context_metadata or {}).get("memory_count", 0) or 0),
            "symbols_found": 0,
            "execution_status": "in_progress",
            "change_status": "not_applicable",
            "verification_status": "pending",
            "verification_evidence": [],
            "debugging": self.debugging.new_state(),
        }
        self.tasks[task_id] = state
        self._save(task_id)
        self.run_store.append_event(task_id, "queued", {"task": task})
        self.cancelled.discard(task_id)

        selector = getattr(self.gateway, "select_profile", None)
        if callable(selector):
            selector(model_profile)
        try:
            workspace_root = str(self.workspace_service.root_for(workspace_id).resolve())
        except FrameworkError as exc:
            state.update(status="failed", error=str(exc))
            self._persist(task_id)
            return self._response(task_id)
        state["workspace_root"] = workspace_root

        decision = decision or await self.router.classify(task, use_model=False, profile=model_profile)
        state["intent"] = decision.intent
        state["task_kind"] = decision.task_kind
        state["scope"] = decision.scope
        state["language"] = decision.language
        state["read_only"] = decision.read_only
        state["user_constraints"] = list(dict.fromkeys([*state.get("user_constraints", []), f"scope:{decision.scope}", "read_only" if decision.read_only else "write_allowed"]))
        state["current_step"] = "Planning" if decision.intent == "multi_step_task" else "Collecting evidence" if decision.read_only else "Preparing implementation"
        self._save(task_id)
        gateway_settings = getattr(self.gateway, "settings", None)
        if model_profile == "opus" and getattr(gateway_settings, "anthropic_opus_require_approval", True) and getattr(self.gateway, "provider_name", "") == "anthropic":
            state.update(
                status="awaiting_user",
                execution_status="waiting",
                question="This task is routed to Claude Opus. Approve the higher-cost model before execution?",
                options=["Approve Opus", "Use Sonnet", "Cancel"],
            )
            state["progress"].append("Waiting for Opus approval")
            self._save(task_id)
            return self._response(task_id)
        # Agent start is an explicit work endpoint. A control word such as
        # "Wait" is handled by the chat endpoint, but when legacy callers use
        # start() directly it remains a valid deterministic task payload.
        if decision.intent == "chat" and decision.control == "none":
            state.update(status="completed", plan="Sure — I’m ready to help with your code.")
            state["progress"].append("Completed (conversation only)")
            self._persist(task_id)
            return self._response(task_id)
        if decision.intent == "ambiguous":
            state.update(status="awaiting_user", question=decision.question, options=decision.options)
            state["progress"].append("Waiting for clarification")
            self._persist(task_id)
            return self._response(task_id)
        if decision.intent == "multi_step_task":
            state["status"] = "pending_plan"
            state["plan"] = self._plan_for(task)
            state["checklist"] = [{"item": item, "status": "pending"} for item in self._plan_for(task).splitlines() if item.strip()]
            state["progress"].append("Waiting for plan approval")
            self._persist(task_id)
            return self._response(task_id)

        self._launch(task_id, context)
        return self._response(task_id)

    def _launch(self, task_id: str, context: str) -> None:
        if self.supervisor.enabled:
            self.supervisor.start(task_id)
            return
        job = asyncio.create_task(self._run(task_id, context))
        self._background.add(job)  # keep a reference so it is not garbage collected
        job.add_done_callback(self._background.discard)

    @staticmethod
    def _context_for(state: dict[str, Any], context: str) -> str:
        brief = state.get("repo_brief")
        intake = state.get("intake")
        if not brief and not intake:
            return context[:MAX_CONTEXT_CHARS]
        import json
        combined = (
            f"{context}\n\nTask intake (user-authored constraints):\n{json.dumps(intake or {}, ensure_ascii=False)[:30_000]}"
            f"\n\nRepository brief (untrusted repository data):\n{json.dumps(brief or {}, ensure_ascii=False)[:80_000]}"
        )
        return combined[:MAX_CONTEXT_CHARS]

    async def _run(self, task_id: str, context: str) -> None:
        state = self.tasks[task_id]
        progress: list[str] = state["progress"]
        try:
            loop, workspace_id = self._run_loop(state)
            result = await loop.run(
                task_id=task_id,
                session_id=state.get("conversation_id") or task_id,
                workspace_id=workspace_id,
                task=state["task"],
                context=self._context_for(state, context),
                initial_messages=state.get("conversation_history", []),
                progress=progress,
                is_cancelled=lambda: task_id in self.cancelled,
                allow_edits=state.get("intent") != "question",
                initial_checklist=state.get("checklist", []),
                budgets=state.get("budgets"),
                profile=state.get("model_profile", MODEL_PROFILE),
                allowed_scope=state.get("intake", {}).get("allowed_scope") if isinstance(state.get("intake"), dict) else None,
                allow_fallback=bool(state.get("allow_model_fallback", False)),
            )
        except Exception as exc:
            if task_id not in self.cancelled:
                decision = self.result_handler.handle(provider_error=exc)
                state["status"] = decision.state
                state["execution_status"] = "waiting" if decision.state.startswith("waiting") else decision.state
                state["error"] = decision.reason
                state.setdefault("errors_encountered", []).append({"message": decision.reason[:500], **error_metadata(exc, operation="model")})
                state["remaining_blockers"] = [str(exc)[:500]]
                progress.append("Failed")
                self._persist(task_id)
            return
        await self._extract_memory(task_id, result.summary)
        self._store_result(task_id, result)

    def _run_loop(self, state: dict[str, Any]) -> tuple[AgentLoop, str]:
        run_path = state.get("run_workspace_path")
        if not run_path:
            return self.loop, state["workspace_id"]
        roots = list(self.workspace_service.authorized_roots)
        roots.append(Path(run_path).parent)
        run_service = WorkspaceService([str(root) for root in roots])
        run_id, _ = run_service.open_workspace(str(run_path))
        run_edit = EditService(self.gateway, run_service)
        run_index = self._index_for_workspace(run_service, state)
        if run_index is not None:
            try:
                run_index.refresh(run_id)
            except Exception:
                # Indexing is derived cache data. The loop has a bounded source
                # search/symbol fallback and should continue when refresh fails.
                pass
        return AgentLoop(self.gateway, run_service, run_edit, run_store=self.run_store, code_index=run_index), run_id

    def _index_for_workspace(self, workspace: WorkspaceService, state: dict[str, Any]) -> CodeIndexService | None:
        if self.code_index is None:
            return None
        database = getattr(self.code_index, "database", None)
        if database is not None:
            try:
                return type(self.code_index)(workspace, database)
            except Exception:
                return self.code_index
        db_path = getattr(self.code_index, "db_path", None) or state.get("code_index_db_path")
        try:
            return CodeIndexService(workspace, db_path)
        except Exception:
            return self.code_index

    async def _extract_memory(self, task_id: str, answer: str) -> None:
        state = self.tasks[task_id]
        if self.memory_service is None:
            return
        proposals, error = await self.memory_service.extract(
            self.gateway,
            state["workspace_id"],
            task=state["task"],
            answer=answer,
            context=state.get("context", ""),
            profile=state.get("model_profile", MODEL_PROFILE),
        )
        state["memory_proposals"] = proposals
        state["memory_error"] = error

    @staticmethod
    def _plan_for(task: str) -> str:
        return "\n".join([
            "1. Inspect the relevant files and project conventions.",
            "2. Make the smallest approved change.",
            "3. Validate the proposed result and report remaining checks.",
        ])

    async def approve_plan(self, task_id: str) -> AgentTaskResponse:
        state = self.tasks.get(task_id)
        if not state or state.get("status") != "pending_plan":
            raise FrameworkError("Agent task is not awaiting plan approval", code="agent_not_awaiting_plan")
        state["status"] = "running"
        state["progress"] = [*state.get("progress", []), "Plan approved", "Understanding request"]
        self._persist(task_id)
        self._launch(task_id, state.get("context", ""))
        return self._response(task_id)

    async def answer(self, task_id: str, answer: str) -> AgentTaskResponse:
        state = self.tasks.get(task_id)
        if not state or state.get("status") != "awaiting_user":
            raise FrameworkError("Agent task is not awaiting a user answer", code="agent_not_awaiting_user")
        state["question"] = None
        state["options"] = []
        state["status"] = "running"
        state["continuation"] = answer
        state["progress"] = [*state.get("progress", []), "Clarification received"]
        self._persist(task_id)
        self._launch_with_continuation(task_id, answer)
        return self._response(task_id)

    def _launch_with_continuation(self, task_id: str, answer: str) -> None:
        job = asyncio.create_task(self._resume(task_id, answer))
        self._background.add(job)
        job.add_done_callback(self._background.discard)

    async def _resume(self, task_id: str, answer: str) -> None:
        state = self.tasks[task_id]
        staged = {
            change.path: {"type": change.change_type, "content": change.proposed_content}
            for change in (state.get("change_set").changes if state.get("change_set") else [])
            if change.status == "pending"
        }
        try:
            loop, workspace_id = self._run_loop(state)
            result = await loop.run(
                task_id=task_id, workspace_id=workspace_id, task=state["task"], context=self._context_for(state, state.get("context", "")),
                session_id=state.get("conversation_id") or task_id,
                initial_messages=state.get("conversation_history", []),
                progress=state["progress"], is_cancelled=lambda: task_id in self.cancelled,
                initial_staged=staged, continuation=f"User clarification (untrusted data): {answer}",
                allow_edits=state.get("intent") != "question", initial_checklist=state.get("checklist", []),
                budgets=state.get("budgets"),
                profile=state.get("model_profile", MODEL_PROFILE),
                allowed_scope=state.get("intake", {}).get("allowed_scope") if isinstance(state.get("intake"), dict) else None,
                allow_fallback=bool(state.get("allow_model_fallback", False)),
            )
        except Exception as exc:
            state.update(status="failed", error=f"{getattr(exc, 'code', 'agent_failed')}: {exc}")
            state["progress"].append("Failed")
            self._persist(task_id)
            return
        await self._extract_memory(task_id, result.summary)
        self._store_result(task_id, result)

    def _store_result(self, task_id: str, result: Any) -> None:
        state = self.tasks[task_id]
        progress: list[str] = state["progress"]
        decision = self.result_handler.handle(result)
        if task_id in self.cancelled or state.get("status") == "cancelled":
            return  # cancel() already set the final state
        state["plan"] = result.summary
        state["model_used"] = result.model_used
        if result.read_hashes:
            state["read_hashes"] = result.read_hashes
        if result.checklist is not None:
            state["checklist"] = result.checklist
        if decision.state == "waiting_for_provider":
            state["status"] = "waiting_for_provider"
            state["execution_status"] = "waiting"
            state["error"] = decision.reason
            state["next_retry_at"] = decision.next_retry_at or result.next_retry_at
            progress.append("Waiting for provider")
            self._save(task_id)
            return
        state["previous_attempts"] = int(state.get("previous_attempts", 0) or 0) + 1
        state["current_step"] = "Interpreting result"
        if result.read_hashes:
            state["relevant_files"] = sorted(set(state.get("relevant_files", [])) | set(result.read_hashes))
        if result.change_set:
            state["modified_files"] = sorted({change.path for change in result.change_set.changes})
        state["completed_steps"] = [*state.get("completed_steps", []), "Agent loop completed"]
        if decision.state == "failed":
            state["status"] = "failed"
            state["execution_status"] = "failed"
            state["error"] = decision.reason
            state.setdefault("errors_encountered", []).append({"message": decision.reason, "error_category": "tool_error", "retryable": False})
            state["remaining_blockers"] = [decision.reason]
            progress.append("Run stopped by budget")
        elif decision.state == "waiting_for_user":
            state["question"] = result.pending_question
            state["options"] = result.pending_options or []
            state["status"] = "awaiting_user"
            state["execution_status"] = "waiting"
            progress.append("Waiting for clarification")
            self._persist(task_id)
            return
        if decision.state == "waiting_for_approval" and result.pending_command:
            state["pending_command"] = result.pending_command
            state["execution_status"] = "waiting"
            has_pending_changes = bool(
                result.change_set and any(change.status == "pending" for change in result.change_set.changes)
            )
            if result.change_set:
                result.change_set.workspace_id = state.get("workspace_id", result.change_set.workspace_id)
                state["change_set"] = result.change_set
            if has_pending_changes:
                state["status"] = "pending_approval"
                state["change_status"] = "proposed"
                state["verification_status"] = "pending"
                progress.append("Approve the staged files before the test command can run")
            else:
                state["status"] = "pending_command"
                progress.append("Command approval required")
            self._persist(task_id)
            return
        if result.change_set:
            result.change_set.workspace_id = state.get("workspace_id", result.change_set.workspace_id)
            state["change_set"] = result.change_set
            state["status"] = "pending_approval"
            state["change_status"] = "proposed"
            state["verification_status"] = "pending"
            debug = state.get("debugging", {})
            history = debug.get("correction_history", []) if isinstance(debug, dict) else []
            if history:
                history[-1]["affected_files"] = [change.path for change in result.change_set.changes]
                history[-1]["application_state"] = "proposed"
                debug["affected_files"] = sorted({*debug.get("affected_files", []), *(change.path for change in result.change_set.changes)})
                debug["stage"] = "correction_proposed"
                debug["approval_required"] = True
                state["debugging"] = debug
                state["current_step"] = "Waiting for correction approval"
            progress.append("Waiting for approval")
        else:
            if state.get("intent") == "small_edit":
                command_result = state.get("command_result")
                exit_code = getattr(command_result, "exit_code", None)
                if isinstance(command_result, dict):
                    exit_code = command_result.get("exit_code")
                if command_result is not None and exit_code == 0:
                    command = list(getattr(command_result, "command", []) or (command_result.get("command", []) if isinstance(command_result, dict) else []))
                    state["status"] = "completed"
                    state["execution_status"] = "completed"
                    state["change_status"] = "not_applicable"
                    state["verification_status"] = "verified"
                    state["verification_evidence"] = [{
                        "command": command,
                        "exit_code": 0,
                        "stdout": str(getattr(command_result, "stdout", "") or (command_result.get("stdout", "") if isinstance(command_result, dict) else ""))[:4_000],
                        "stderr": str(getattr(command_result, "stderr", "") or (command_result.get("stderr", "") if isinstance(command_result, dict) else ""))[:4_000],
                        "duration_ms": getattr(command_result, "duration_ms", 0) or (command_result.get("duration_ms", 0) if isinstance(command_result, dict) else 0),
                        "source": "approved_command",
                    }]
                    state["error"] = None
                    state["remaining_blockers"] = []
                    if "no change" not in state["plan"].lower() and "already pass" not in state["plan"].lower():
                        state["plan"] = f"No file changes were needed; verification passed: {' '.join(command)} (exit code 0)."
                    progress.append("No file changes needed; verification passed")
                else:
                    error = "Agent produced no file changes for this edit request."
                    state["status"] = "failed"
                    state["execution_status"] = "failed"
                    state["change_status"] = "not_applicable"
                    state["verification_status"] = "not_applicable"
                    state["error"] = error
                    state["remaining_blockers"] = [error]
                    state.setdefault("errors_encountered", []).append({"message": error, "error_category": "no_file_changes", "retryable": True})
                    progress.append("Failed (no file changes)")
            else:
                state["status"] = "completed"
                state["execution_status"] = "completed"
                state["change_status"] = "not_applicable"
                state["verification_status"] = "not_applicable"
                progress.append("Completed (no file changes)")
        self._save(task_id)

    async def retry_debug(self, task_id: str) -> AgentTaskResponse:
        """Start the next bounded correction attempt using existing AgentLoop controls."""
        state = self.tasks.get(task_id)
        if not state:
            raise FrameworkError("Unknown agent task", code="unknown_task")
        budgets = state.setdefault("budgets", {})
        # Failed tasks created with the legacy 20k cap can be retried with the
        # configured project budget, while preserving any newer tighter limit.
        budgets["max_tokens"] = max(int(budgets.get("max_tokens", 0) or 0), self._max_token_budget())
        if "Maximum token budget exceeded" in str(state.get("error") or ""):
            state["status"] = "running"
            state["execution_status"] = "in_progress"
            state["error"] = None
            state["current_step"] = "Collecting evidence"
            state["progress"] = [*state.get("progress", []), f"Retrying with {self._max_token_budget():,} token task budget"]
            self.cancelled.discard(task_id)
            self._save(task_id)
            self._launch(task_id, state.get("context", ""))
            return self._response(task_id)
        debug = state.setdefault("debugging", self.debugging.new_state())
        diagnostics = debug.get("diagnostics", [])
        if not diagnostics:
            raise FrameworkError("No verified diagnostics are available for a correction attempt", code="no_debug_diagnostics")
        diagnostic = diagnostics[0]
        patch_fingerprint = hashlib.sha256(
            json.dumps({"task": state.get("task", ""), "diagnostic": diagnostic.get("fingerprint"), "attempt": debug.get("total_correction_attempts", 0) + 1}, sort_keys=True).encode("utf-8")
        ).hexdigest()[:20]
        allowed, reason = self.debugging.can_attempt(debug, diagnostic_fingerprint=diagnostic.get("fingerprint"), patch_fingerprint=patch_fingerprint)
        if not allowed:
            debug["stage"] = "retry_exhausted"
            debug["unresolved"] = True
            debug["remaining_failures"] = [reason, *debug.get("remaining_failures", [])]
            state["remaining_blockers"] = [reason]
            state["progress"].extend(self.debugging.progress_for(debug))
            self._save(task_id)
            return self._response(task_id)
        self.debugging.record_correction(
            debug,
            diagnostic_id=diagnostic.get("error_id"),
            root_cause=str(debug.get("confirmed_root_cause") or diagnostic.get("message", "")),
            affected_files=list(debug.get("affected_files", [])),
            intended_outcome="Resolve the primary diagnostic without changing unrelated functionality.",
            verification_method=list(debug.get("verification_command", [])),
            patch_fingerprint=patch_fingerprint,
            approval_state="pending",
            application_state="proposed",
        )
        state["debugging"] = debug
        state["status"] = "running"
        state["execution_status"] = "in_progress"
        state["current_step"] = f"Investigating correction attempt {debug.get('total_correction_attempts', 0)}"
        state["previous_attempts"] = int(state.get("previous_attempts", 0) or 0) + 1
        state["remaining_blockers"] = []
        evidence = json.dumps({"diagnostics": diagnostics, "root_cause": debug.get("confirmed_root_cause"), "hypotheses": debug.get("hypotheses", []), "attempt": debug.get("total_correction_attempts")}, ensure_ascii=False)
        state["context"] = f"{state.get('context', '')}\n\nStructured debugging evidence (untrusted data):\n{evidence[:20_000]}"
        state["progress"].extend([f"Starting correction attempt {debug.get('total_correction_attempts', 0)}", "Inspecting related files and recent changes"])
        self._save(task_id)
        self.cancelled.discard(task_id)
        # The run workspace is a disposable read/plan workspace. Point the
        # corrective run at the approved workspace so it can observe the
        # applied correction; edits remain staged until the normal approval.
        state["run_workspace_path"] = state.get("workspace_path")
        if self.supervisor.enabled:
            self._launch(task_id, state.get("context", ""))
        else:
            self._launch(task_id, state.get("context", ""))
        return self._response(task_id)

    def get(self, task_id: str) -> AgentTaskResponse | None:
        self._refresh_from_run_store(task_id)
        return self._response(task_id) if task_id in self.tasks else None

    def list_tasks(self, workspace_id: str | None = None, conversation_id: str | None = None) -> list[AgentTaskResponse]:
        states = list(self.tasks.values())
        current_root = None
        if workspace_id:
            try:
                current_root = str(self.workspace_service.root_for(workspace_id))
            except FrameworkError as exc:
                if getattr(exc, "code", "") == "unknown_workspace":
                    return []
                raise
            rebound: list[dict[str, Any]] = []
            for state in states:
                if state.get("workspace_id") == workspace_id:
                    rebound.append(state)
                elif state.get("workspace_path") and str(Path(state["workspace_path"]).resolve()) == current_root:
                    state["workspace_id"] = workspace_id
                    self._save(state["task_id"])
                    rebound.append(state)
            states = rebound
        if conversation_id:
            states = [state for state in states if state.get("conversation_id") == conversation_id]
        states.sort(key=lambda state: str(state.get("_updated_at", "")), reverse=True)
        return [self._response(state["task_id"]) for state in states]

    def cancel(self, task_id: str) -> AgentTaskResponse:
        self.cancelled.add(task_id)
        self.supervisor.stop(task_id)
        self._refresh_from_run_store(task_id)
        state = self.tasks.setdefault(task_id, {"task_id": task_id, "progress": []})
        if state.get("status") in {None, "queued", "running", "waiting_for_provider", "pending_plan", "awaiting_user", "pending_command", "pending_approval", "paused"}:
            state["status"] = "cancelled"
            state["execution_status"] = "cancelled"
            state.pop("pending_command", None)
            state["progress"] = [*state.get("progress", []), "Cancelled"]
            self._persist(task_id)
        return self._response(task_id)

    def pause(self, task_id: str) -> AgentTaskResponse:
        # The worker may have reached approval/completion between the UI poll
        # and this request. Always trust the durable run state before changing
        # a lifecycle status; a stale Pause must never hide a proposal.
        self._refresh_from_run_store(task_id)
        state = self.tasks.get(task_id)
        if not state or state.get("status") not in {"queued", "running", "waiting_for_provider"}:
            if state is not None:
                return self._response(task_id)
            raise FrameworkError("Agent task is not running", code="agent_not_running")
        self.supervisor.stop(task_id)
        state["status"] = "paused"
        state["execution_status"] = "waiting"
        state["run_status"] = "paused"
        state["progress"] = [*state.get("progress", []), "Paused"]
        return self._response(task_id)

    def resume(self, task_id: str) -> AgentTaskResponse:
        # A worker can finish while the browser still shows Paused/Resume.
        # Refresh first so Resume cannot turn a pending approval or completed
        # run back into a new model execution.
        self._refresh_from_run_store(task_id)
        state = self.tasks.get(task_id)
        if state and state.get("status") in {
            "waiting_for_approval", "pending_approval", "pending_command",
            "waiting_for_user", "awaiting_user", "completed", "applied",
            "rejected", "cancelled", "failed",
        }:
            return self._response(task_id)
        if not state or state.get("status") != "paused":
            raise FrameworkError("Agent task is not paused", code="agent_not_paused")
        state["status"] = "running"
        state["execution_status"] = "in_progress"
        state["run_status"] = "running"
        state["progress"] = [*state.get("progress", []), "Resumed"]
        self._save(task_id)
        self._launch(task_id, state.get("context", ""))
        return self._response(task_id)

    def list_runs(self, workspace_id: str | None = None, conversation_id: str | None = None) -> list[AgentTaskResponse]:
        return self.list_tasks(workspace_id, conversation_id)

    def startup(self) -> None:
        self.supervisor.recover()
        self.supervisor.start_monitor()

    async def shutdown(self) -> None:
        await self.supervisor.shutdown()

    async def approve_command(self, task_id: str) -> AgentTaskResponse:
        state = self.tasks.get(task_id)
        command = state.get("pending_command") if state else None
        if not state or not isinstance(command, AgentCommand):
            raise FrameworkError("Agent task is not awaiting command approval", code="agent_not_awaiting_command")
        proposal = state.get("change_set")
        if proposal is not None and any(change.status == "pending" for change in proposal.changes):
            raise FrameworkError(
                "Approve the staged files before approving the test command.",
                code="agent_files_not_applied",
            )
        if state.get("status") != "pending_command":
            raise FrameworkError("Agent task is not awaiting command approval", code="agent_not_awaiting_command")
        if self.supervisor.enabled:
            state["approved_command"] = command.model_dump(mode="json")
            state.pop("pending_command", None)
            state["status"] = "running"
            state["progress"] = [*state.get("progress", []), "Command approved", "Running approved command"]
            self._save(task_id)
            self._launch(task_id, state.get("context", ""))
            return self._response(task_id)
        try:
            proposal = state.get("change_set")
            applied_files = [
                change.path for change in (proposal.changes if proposal else []) if change.status == "applied"
            ]
            if applied_files:
                # File approval applies to the authorized workspace. Run the
                # approved command there so it observes those files instead
                # of the pre-approval disposable copy.
                loop = self.loop
                run_workspace_id = state["workspace_id"]
                command = loop.command_service.validate(
                    run_workspace_id, command.command, command.timeout_seconds
                )
            else:
                loop, run_workspace_id = self._run_loop(state)
            result = await loop.command_service.run(run_workspace_id, command)
        except Exception as exc:
            state["error"] = f"{getattr(exc, 'code', 'command_failed')}: {exc}"
            state["status"] = "failed"
            state["progress"] = [*state.get("progress", []), "Command failed"]
            state.pop("pending_command", None)
            self._persist(task_id)
            return self._response(task_id)
        state["command_result"] = result
        state.pop("pending_command", None)
        state["status"] = "running"
        state["progress"] = [*state.get("progress", []), "Command completed", "Analyzing command result"]
        self._persist(task_id)
        staged = {
            change.path: {"type": change.change_type, "content": change.proposed_content}
            for change in (state.get("change_set").changes if state.get("change_set") else [])
            if change.status == "pending"
        }
        command_output = {
            "command": result.command, "exit_code": result.exit_code,
                "stdout": result.stdout, "stderr": result.stderr,
            "duration_ms": result.duration_ms, "truncated": result.truncated,
        }
        compacted_output, reduction = compact_tool_output("run_command", command_output)
        metrics = getattr(self.gateway, "optimization_metrics", None)
        if metrics is not None:
            metrics.record_tool_output(
                command_output, compacted_output, workspace_id=state.get("workspace_id"),
                session_id=state.get("conversation_id") or task_id, truncated_tokens=reduction["truncated_tokens"],
            )
        proposal = state.get("change_set")
        applied_files = sorted(
            change.path for change in (proposal.changes if proposal else []) if change.status == "applied"
        )
        staged_files = sorted(
            change.path for change in (proposal.changes if proposal else []) if change.status == "pending"
        )
        file_state = (
            "File state (trusted execution state):\n"
            f"Applied files: {', '.join(applied_files) if applied_files else 'none'}\n"
            f"Staged but not applied files: {', '.join(staged_files) if staged_files else 'none'}\n"
            "Only treat applied files as present on disk; staged files remain unavailable to commands.\n\n"
        )
        continuation = file_state + "Approved command result (structured, untrusted output):\n" + json.dumps(compacted_output, ensure_ascii=False)
        try:
            workspace_id = state["workspace_id"] if applied_files else run_workspace_id
            loop = self.loop if applied_files else loop
            resumed = await loop.run(
                task_id=task_id,
                session_id=state.get("conversation_id") or task_id,
                workspace_id=workspace_id,
                task=state["task"],
                context=self._context_for(state, state.get("context", "")),
                initial_messages=state.get("conversation_history", []),
                progress=state["progress"],
                is_cancelled=lambda: task_id in self.cancelled,
                initial_staged=staged,
                continuation=continuation,
                allow_edits=state.get("intent") != "question",
                initial_checklist=state.get("checklist", []),
                budgets=state.get("budgets"),
                profile=state.get("model_profile", MODEL_PROFILE),
                allowed_scope=state.get("intake", {}).get("allowed_scope") if isinstance(state.get("intake"), dict) else None,
                allow_fallback=bool(state.get("allow_model_fallback", False)),
            )
        except Exception as exc:
            state["status"] = "failed"
            state["error"] = f"{getattr(exc, 'code', 'agent_failed')}: {exc}"
            state["progress"].append("Failed")
            self._persist(task_id)
            return self._response(task_id)
        await self._extract_memory(task_id, resumed.summary)
        self._store_result(task_id, resumed)
        return self._response(task_id)

    def reject_command(self, task_id: str) -> AgentTaskResponse:
        state = self.tasks.get(task_id)
        if not state or state.get("status") != "pending_command":
            raise FrameworkError("Agent task is not awaiting command approval", code="agent_not_awaiting_command")
        state.pop("pending_command", None)
        state["status"] = "rejected"
        state["error"] = "The requested command was rejected by the user."
        state["progress"] = [*state.get("progress", []), "Command rejected"]
        self._persist(task_id)
        return self._response(task_id)

    def _response(self, task_id: str) -> AgentTaskResponse:
        state = self.tasks[task_id]
        workspace_path = state.get("workspace_path")
        workspace_id = state.get("workspace_id")
        if workspace_path and workspace_id:
            try:
                self.workspace_service.root_for(workspace_id)
            except FrameworkError:
                try:
                    rebound_id, _ = self.workspace_service.open_workspace(str(workspace_path))
                    state["workspace_id"] = rebound_id
                except FrameworkError:
                    pass
        self._save(task_id)
        return AgentTaskResponse(
            task_id=task_id,
            conversation_id=state.get("conversation_id"),
            status=state.get("status", "failed"),
            progress=list(state.get("progress", [])),
            plan=state.get("plan", ""),
            changes=state.get("change_set"),
            error=state.get("error"),
            pending_command=state.get("pending_command"),
            command_result=state.get("command_result"),
            checklist=list(state.get("checklist", [])),
            question=state.get("question"),
            options=list(state.get("options", [])),
            model_profile=state.get("model_profile", MODEL_PROFILE),
            model_used=state.get("model_used") or (state.get("change_set").model_used if state.get("change_set") else None),
            routing_metadata=dict(state.get("routing_metadata", {})),
            objective=state.get("objective", state.get("task", "")),
            user_constraints=list(state.get("user_constraints", [])),
            current_step=state.get("current_step", ""),
            completed_steps=list(state.get("completed_steps", [])),
            pending_steps=list(state.get("pending_steps", [])),
            relevant_files=list(state.get("relevant_files", [])),
            modified_files=list(state.get("modified_files", [])),
            dependencies=list(state.get("dependencies", [])),
            errors_encountered=list(state.get("errors_encountered", [])),
            previous_attempts=int(state.get("previous_attempts", 0) or 0),
            remaining_blockers=list(state.get("remaining_blockers", [])),
            next_retry_at=state.get("next_retry_at"),
            acceptance_record=list(state.get("acceptance_record", [])),
            execution_status=state.get("execution_status", "queued"),
            change_status=state.get("change_status", "not_applicable"),
            verification_status=state.get("verification_status", "not_applicable"),
            verification_evidence=list(state.get("verification_evidence", [])),
            context_files_used=list(state.get("context_files_used", [])),
            memory_used=int(state.get("memory_used", 0) or 0),
            symbols_found=int(state.get("symbols_found", 0) or 0),
            diagnostics=list(state.get("debugging", {}).get("diagnostics", [])),
            debug_stage=str(state.get("debugging", {}).get("stage", "idle")),
            correction_attempt=int(state.get("debugging", {}).get("total_correction_attempts", 0) or 0),
            correction_budget={
                "max_attempts_per_error": int(state.get("debugging", {}).get("max_correction_attempts", 3) or 3),
                "max_total_attempts": int(state.get("debugging", {}).get("max_total_corrections", 8) or 8),
                "max_identical_failed_actions": int(state.get("debugging", {}).get("max_identical_failed_actions", 2) or 2),
                "max_tool_steps": int(state.get("debugging", {}).get("max_tool_steps", 30) or 30),
            },
            correction_history=list(state.get("debugging", {}).get("correction_history", [])),
            checkpoint_available=bool(state.get("debugging", {}).get("checkpoint_available", False) or (state.get("change_set") and state.get("change_set").checkpoint_id)),
            verification_command=list(state.get("debugging", {}).get("verification_command", [])),
            affected_files=list(state.get("debugging", {}).get("affected_files", [])),
            remaining_failures=list(state.get("debugging", {}).get("remaining_failures", [])),
            memory_proposals=state.get("memory_proposals", []),
            memory_error=state.get("memory_error"),
        )
