"""Agent Mode service: runs the model-driven tool loop in the background.

The HTTP request returns immediately with status "running". The UI polls
GET /agent/{task_id} to show live progress, then approves the staged changes
through the existing approve endpoint.
"""

from __future__ import annotations

import asyncio
from typing import Any

from backend.agents.development.router import IntentDecision, IntentRouter
from backend.agents.development.schemas import AgentCommand, AgentTaskResponse
from backend.agents.development.config import MODEL_PROFILE
from backend.core.exceptions import FrameworkError
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop
from backend.services.edit_service import EditService
from backend.services.workspace_service import WorkspaceService
from backend.tools.repository import RepositoryTools


class AgentService:
    def __init__(self, gateway: ModelGateway, workspace_service: WorkspaceService, edit_service: EditService, git_service: Any | None = None):
        self.gateway = gateway
        self.workspace_service = workspace_service
        self.edit_service = edit_service
        self.tools = RepositoryTools(workspace_service)
        self.loop = AgentLoop(gateway, workspace_service, edit_service, git_service=git_service)
        self.router = IntentRouter(gateway)
        # Kept compatible with the approve route: it reads status, workspace_id,
        # change_set, plan and progress from these state dicts.
        self.tasks: dict[str, dict[str, Any]] = {}
        self.cancelled: set[str] = set()
        self._background: set[asyncio.Task] = set()

    async def start(self, task_id: str, workspace_id: str, task: str, context: str, decision: IntentDecision | None = None, model_profile: str = MODEL_PROFILE) -> AgentTaskResponse:
        existing = self.tasks.get(task_id)
        if existing and existing.get("status") == "running":
            return self._response(task_id)

        state: dict[str, Any] = {
            "task_id": task_id,
            "workspace_id": workspace_id,
            "task": task,
            "context": context,
            "progress": ["Understanding request", "Validating workspace"],
            "status": "running",
            "plan": "",
            "model_profile": model_profile,
        }
        self.tasks[task_id] = state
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
        job = asyncio.create_task(self._run(task_id, context))
        self._background.add(job)  # keep a reference so it is not garbage collected
        job.add_done_callback(self._background.discard)

    async def _run(self, task_id: str, context: str) -> None:
        state = self.tasks[task_id]
        progress: list[str] = state["progress"]
        try:
            result = await self.loop.run(
                task_id=task_id,
                workspace_id=state["workspace_id"],
                task=state["task"],
                context=context,
                progress=progress,
                is_cancelled=lambda: task_id in self.cancelled,
                allow_edits=state.get("intent") != "question",
                initial_checklist=state.get("checklist", []),
                profile=state.get("model_profile", MODEL_PROFILE),
            )
        except Exception as exc:
            if task_id not in self.cancelled:
                state["status"] = "failed"
                state["error"] = f"{getattr(exc, 'code', 'agent_failed')}: {exc}"
                progress.append("Failed")
            return

        self._store_result(task_id, result)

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
        state["progress"] = [*state.get("progress", []), "Clarification received"]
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
            result = await self.loop.run(
                task_id=task_id, workspace_id=state["workspace_id"], task=state["task"], context=state.get("context", ""),
                progress=state["progress"], is_cancelled=lambda: task_id in self.cancelled,
                initial_staged=staged, continuation=f"User clarification (untrusted data): {answer}",
                allow_edits=state.get("intent") != "question", initial_checklist=state.get("checklist", []),
                profile=state.get("model_profile", MODEL_PROFILE),
            )
        except Exception as exc:
            state.update(status="failed", error=f"{getattr(exc, 'code', 'agent_failed')}: {exc}")
            state["progress"].append("Failed")
            return
        self._store_result(task_id, result)

    def _store_result(self, task_id: str, result: Any) -> None:
        state = self.tasks[task_id]
        progress: list[str] = state["progress"]
        if task_id in self.cancelled:
            return  # cancel() already set the final state
        state["plan"] = result.summary
        state["model_used"] = result.model_used
        if result.checklist is not None:
            state["checklist"] = result.checklist
        if result.pending_question:
            state["question"] = result.pending_question
            state["options"] = result.pending_options or []
            state["status"] = "awaiting_user"
            progress.append("Waiting for clarification")
            return
        if result.pending_command:
            state["pending_command"] = result.pending_command
            state["status"] = "pending_command"
            if result.change_set:
                state["change_set"] = result.change_set
            progress.append("Command approval required")
            return
        if result.change_set:
            state["change_set"] = result.change_set
            state["status"] = "pending_approval"
            progress.append("Waiting for approval")
        else:
            state["status"] = "completed"
            progress.append("Completed (no file changes)")

    def get(self, task_id: str) -> AgentTaskResponse | None:
        return self._response(task_id) if task_id in self.tasks else None

    def cancel(self, task_id: str) -> AgentTaskResponse:
        self.cancelled.add(task_id)
        state = self.tasks.setdefault(task_id, {"task_id": task_id, "progress": []})
        if state.get("status") in {None, "running", "pending_plan", "awaiting_user", "pending_command", "pending_approval"}:
            state["status"] = "cancelled"
            state.pop("pending_command", None)
            state["progress"] = [*state.get("progress", []), "Cancelled"]
        return self._response(task_id)

    async def approve_command(self, task_id: str) -> AgentTaskResponse:
        state = self.tasks.get(task_id)
        command = state.get("pending_command") if state else None
        if not state or state.get("status") != "pending_command" or not isinstance(command, AgentCommand):
            raise FrameworkError("Agent task is not awaiting command approval", code="agent_not_awaiting_command")
        try:
            result = await self.loop.command_service.run(state["workspace_id"], command)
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
            resumed = await self.loop.run(
                task_id=task_id,
                workspace_id=state["workspace_id"],
                task=state["task"],
                context=state.get("context", ""),
                progress=state["progress"],
                is_cancelled=lambda: task_id in self.cancelled,
                initial_staged=staged,
                continuation=continuation,
                allow_edits=state.get("intent") != "question",
                initial_checklist=state.get("checklist", []),
                profile=state.get("model_profile", MODEL_PROFILE),
            )
        except Exception as exc:
            state["status"] = "failed"
            state["error"] = f"{getattr(exc, 'code', 'agent_failed')}: {exc}"
            state["progress"].append("Failed")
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
        return AgentTaskResponse(
            task_id=task_id,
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
        )
