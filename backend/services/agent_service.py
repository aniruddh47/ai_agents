"""Agent Mode service: runs the model-driven tool loop in the background.

The HTTP request returns immediately with status "running". The UI polls
GET /agent/{task_id} to show live progress, then approves the staged changes
through the existing approve endpoint.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from backend.agents.development.router import IntentDecision, IntentRouter
from backend.agents.development.schemas import AgentCommand, AgentCommandResult, AgentTaskResponse
from backend.agents.development.config import MAX_CONTEXT_CHARS, MODEL_PROFILE
from backend.core.exceptions import FrameworkError
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop
from backend.services.agent_task_store import AgentTaskStore
from backend.services.agent_supervisor import AgentWorkerSupervisor
from backend.services.code_index_service import CodeIndexService
from backend.services.edit_service import EditService
from backend.services.memory_service import MemoryService
from backend.services.run_store import RunStore
from backend.services.run_workspace import RunWorkspaceManager
from backend.services.workspace_service import WorkspaceService
from backend.tools.repository import RepositoryTools


class AgentService:
    def __init__(self, gateway: ModelGateway, workspace_service: WorkspaceService, edit_service: EditService, git_service: Any | None = None, task_store: AgentTaskStore | None = None, run_store: RunStore | None = None, worker_mode: bool = False, run_workspace_manager: RunWorkspaceManager | None = None, code_index: CodeIndexService | None = None, memory_service: MemoryService | None = None):
        self.gateway = gateway
        self.workspace_service = workspace_service
        self.edit_service = edit_service
        self.tools = RepositoryTools(workspace_service)
        self.run_store = run_store or RunStore()
        self.loop = AgentLoop(gateway, workspace_service, edit_service, git_service=git_service, run_store=self.run_store, code_index=code_index)
        self.router = IntentRouter(gateway)
        self.task_store = task_store or AgentTaskStore()
        self.run_workspace_manager = run_workspace_manager or RunWorkspaceManager(self.run_store.db_path.parent / "runs")
        self.code_index = code_index
        self.memory_service = memory_service
        # Kept compatible with the approve route: it reads status, workspace_id,
        # change_set, plan and progress from these state dicts.
        self.tasks: dict[str, dict[str, Any]] = {}
        self.cancelled: set[str] = set()
        self._background: set[asyncio.Task] = set()
        self.supervisor = AgentWorkerSupervisor(self.run_store, enabled=worker_mode)
        self._load_tasks()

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
            self.task_store.save(state)
            self.run_store.save_state(state, phase=str(state.get("phase", "")))

    async def start(self, task_id: str, workspace_id: str, task: str, context: str, decision: IntentDecision | None = None, model_profile: str = MODEL_PROFILE, conversation_id: str | None = None, intake: dict[str, Any] | None = None) -> AgentTaskResponse:
        existing = self.tasks.get(task_id)
        if existing and existing.get("status") == "running":
            return self._response(task_id)

        source_root = self.workspace_service.root_for(workspace_id)
        intake = intake or {}
        run_workspace = self.run_workspace_manager.prepare(task_id, source_root, base_ref=intake.get("base_branch"))
        brief = self.run_workspace_manager.repo_brief(run_workspace.path)
        state: dict[str, Any] = {
            "task_id": task_id,
            "workspace_id": workspace_id,
            "task": task,
            "context": context,
            "conversation_id": conversation_id,
            "workspace_path": str(self.workspace_service.root_for(workspace_id)),
            "run_workspace_path": str(run_workspace.path),
            "worktree_path": str(run_workspace.path),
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
            "budgets": {
                "max_steps": 14,
                "max_wall_time_seconds": 300,
                "max_tokens": 20_000,
                "max_tool_calls": 100,
                "max_repeated_failures": 2,
            },
        }
        self.tasks[task_id] = state
        self._save(task_id)
        self.run_store.append_event(task_id, "queued", {"task": task})
        self.cancelled.discard(task_id)

        selector = getattr(self.gateway, "select_profile", None)
        if callable(selector):
            selector(model_profile)
        try:
            self.workspace_service.root_for(workspace_id)
        except FrameworkError as exc:
            state.update(status="failed", error=str(exc))
            return self._response(task_id)

        decision = decision or await self.router.classify(task, use_model=False, profile=model_profile)
        state["intent"] = decision.intent
        if decision.intent == "chat":
            state.update(status="completed", plan="Sure — I’m ready to help with your code.")
            state["progress"].append("Completed (conversation only)")
            return self._response(task_id)
        if decision.intent == "ambiguous":
            state.update(status="awaiting_user", question=decision.question, options=decision.options)
            state["progress"].append("Waiting for clarification")
            return self._response(task_id)
        if decision.intent == "multi_step_task":
            state["status"] = "pending_plan"
            state["plan"] = self._plan_for(task)
            state["checklist"] = [{"item": item, "status": "pending"} for item in self._plan_for(task).splitlines() if item.strip()]
            state["progress"].append("Waiting for plan approval")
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
                workspace_id=workspace_id,
                task=state["task"],
                context=self._context_for(state, context),
                progress=progress,
                is_cancelled=lambda: task_id in self.cancelled,
                allow_edits=state.get("intent") != "question",
                initial_checklist=state.get("checklist", []),
                budgets=state.get("budgets"),
                profile=state.get("model_profile", MODEL_PROFILE),
                allowed_scope=state.get("intake", {}).get("allowed_scope") if isinstance(state.get("intake"), dict) else None,
                allow_fallback=False,
            )
        except Exception as exc:
            if task_id not in self.cancelled:
                state["status"] = "failed"
                state["error"] = f"{getattr(exc, 'code', 'agent_failed')}: {exc}"
                progress.append("Failed")
                self._save(task_id)
            return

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
        return AgentLoop(self.gateway, run_service, run_edit, run_store=self.run_store), run_id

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
        if self.supervisor.enabled:
            self._launch(task_id, state.get("context", ""))
        else:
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
                progress=state["progress"], is_cancelled=lambda: task_id in self.cancelled,
                initial_staged=staged, continuation=f"User clarification (untrusted data): {answer}",
                allow_edits=state.get("intent") != "question", initial_checklist=state.get("checklist", []),
                budgets=state.get("budgets"),
                profile=state.get("model_profile", MODEL_PROFILE),
                allowed_scope=state.get("intake", {}).get("allowed_scope") if isinstance(state.get("intake"), dict) else None,
                allow_fallback=False,
            )
        except Exception as exc:
            state.update(status="failed", error=f"{getattr(exc, 'code', 'agent_failed')}: {exc}")
            state["progress"].append("Failed")
            self._save(task_id)
            return
        self._store_result(task_id, result)

    def _store_result(self, task_id: str, result: Any) -> None:
        state = self.tasks[task_id]
        progress: list[str] = state["progress"]
        if task_id in self.cancelled:
            return  # cancel() already set the final state
        state["plan"] = result.summary
        state["model_used"] = result.model_used
        if result.read_hashes:
            state["read_hashes"] = result.read_hashes
        if result.checklist is not None:
            state["checklist"] = result.checklist
        if result.provider_error and result.next_retry_at:
            state["status"] = "waiting_for_provider"
            state["error"] = result.provider_error
            state["next_retry_at"] = result.next_retry_at
            progress.append("Waiting for provider")
            self._save(task_id)
            return
        if result.budget_reason:
            state["status"] = "failed"
            state["error"] = result.budget_reason
            progress.append("Run stopped by budget")
        elif result.pending_question:
            state["question"] = result.pending_question
            state["options"] = result.pending_options or []
            state["status"] = "awaiting_user"
            progress.append("Waiting for clarification")
            self._save(task_id)
            return
        if result.pending_command:
            state["pending_command"] = result.pending_command
            state["status"] = "pending_command"
            if result.change_set:
                result.change_set.workspace_id = state.get("workspace_id", result.change_set.workspace_id)
                state["change_set"] = result.change_set
            progress.append("Command approval required")
            self._save(task_id)
            return
        if result.change_set:
            result.change_set.workspace_id = state.get("workspace_id", result.change_set.workspace_id)
            state["change_set"] = result.change_set
            state["status"] = "pending_approval"
            progress.append("Waiting for approval")
        else:
            state["status"] = "completed"
            progress.append("Completed (no file changes)")
        self._save(task_id)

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
            state.pop("pending_command", None)
            state["progress"] = [*state.get("progress", []), "Cancelled"]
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
        if not state or state.get("status") != "pending_command" or not isinstance(command, AgentCommand):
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
            loop, run_workspace_id = self._run_loop(state)
            result = await loop.command_service.run(run_workspace_id, command)
        except Exception as exc:
            state["error"] = f"{getattr(exc, 'code', 'command_failed')}: {exc}"
            state["status"] = "failed"
            state["progress"] = [*state.get("progress", []), "Command failed"]
            state.pop("pending_command", None)
            return self._response(task_id)
        state["command_result"] = result
        state.pop("pending_command", None)
        state["status"] = "running"
        state["progress"] = [*state.get("progress", []), "Command completed", "Analyzing command result"]
        staged = {
            change.path: {"type": change.change_type, "content": change.proposed_content}
            for change in (state.get("change_set").changes if state.get("change_set") else [])
            if change.status == "pending"
        }
        continuation = (
            f"Approved command: {result.command}\nExit code: {result.exit_code}\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
        try:
            loop, workspace_id = self._run_loop(state)
            resumed = await loop.run(
                task_id=task_id,
                workspace_id=workspace_id,
                task=state["task"],
                context=self._context_for(state, state.get("context", "")),
                progress=state["progress"],
                is_cancelled=lambda: task_id in self.cancelled,
                initial_staged=staged,
                continuation=continuation,
                allow_edits=state.get("intent") != "question",
                initial_checklist=state.get("checklist", []),
                budgets=state.get("budgets"),
                profile=state.get("model_profile", MODEL_PROFILE),
                allowed_scope=state.get("intake", {}).get("allowed_scope") if isinstance(state.get("intake"), dict) else None,
                allow_fallback=False,
            )
        except Exception as exc:
            state["status"] = "failed"
            state["error"] = f"{getattr(exc, 'code', 'agent_failed')}: {exc}"
            state["progress"].append("Failed")
            self._save(task_id)
            return self._response(task_id)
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
            next_retry_at=state.get("next_retry_at"),
            acceptance_record=list(state.get("acceptance_record", [])),
        )
