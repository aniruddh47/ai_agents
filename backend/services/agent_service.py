"""Agent Mode service: runs the model-driven tool loop in the background.

The HTTP request returns immediately with status "running". The UI polls
GET /agent/{task_id} to show live progress, then approves the staged changes
through the existing approve endpoint.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Any

from backend.agents.development.router import IntentDecision, IntentRouter
from backend.agents.development.schemas import AgentCommand, AgentTaskResponse, VerificationAttempt
from backend.agents.development.config import MODEL_PROFILE
from backend.core.exceptions import FrameworkError
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop
from backend.services.edit_service import EditService
from backend.services.workspace_service import WorkspaceService
from backend.services.verification_service import VerificationService
from backend.services.agent_insights_service import AgentInsightsService
from backend.services.debugging_service import DebuggingEngine
from backend.tools.repository import RepositoryTools
from backend.core.security import redact_secrets

logger = logging.getLogger(__name__)


class AgentService:
    def __init__(self, gateway: ModelGateway, workspace_service: WorkspaceService, edit_service: EditService, git_service: Any | None = None, extension_service: Any | None = None, web_research_service: Any | None = None, insights_service: AgentInsightsService | None = None):
        self.gateway = gateway
        self.workspace_service = workspace_service
        self.edit_service = edit_service
        self.tools = RepositoryTools(workspace_service)
        self.loop = AgentLoop(gateway, workspace_service, edit_service, git_service=git_service)
        self.verification_service = VerificationService(workspace_service, self.loop.command_service)
        self.debugging = DebuggingEngine()
        self.extension_service = extension_service
        self.web_research_service = web_research_service
        self.insights_service = insights_service
        self.router = IntentRouter(gateway)
        # Kept compatible with the approve route: it reads status, workspace_id,
        # change_set, plan and progress from these state dicts.
        self.tasks: dict[str, dict[str, Any]] = {}
        self.cancelled: set[str] = set()
        self._background: set[asyncio.Task] = set()

    async def start(self, task_id: str, workspace_id: str, task: str, context: str, decision: IntentDecision | None = None, model_profile: str = MODEL_PROFILE, profile_id: str | None = None, internet_access: bool = True, inspected_files: list[str] | None = None, conversation_id: str | None = None) -> AgentTaskResponse:
        existing = self.tasks.get(task_id)
        if existing and (existing.get("extension_profile_id") or "local-default") != (profile_id or "local-default"):
            raise FrameworkError("Agent task is not available in this profile", code="unknown_task")
        if existing and existing.get("status") == "running":
            return self._response(task_id)

        state: dict[str, Any] = {
            "task_id": task_id,
            "workspace_id": workspace_id,
            "task": task,
            "conversation_id": conversation_id,
            "profile_id": profile_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "latency_ms": 0,
            "execution_ms": 0,
            "model_calls": 0,
            "tool_calls": 0,
            "failed_tool_calls": 0,
            "api_failures": 0,
            "context": context,
            "inspected_files": list(inspected_files or []),
            "modified_files": [],
            "verification_status": "not_started",
            "verification_attempts": [],
            "repair_attempts": 0,
            "verification_plan": [],
            "verification_index": 0,
            "verification_failures_seen": set(),
            "progress": ["Understanding request", "Reading project files", "Planning changes"],
            "status": "running",
            "plan": "",
            "model_profile": model_profile,
            "extension_profile_id": profile_id,
            "internet_access": internet_access,
            "enabled_extensions": [],
            "validation_attempts": 0,
        }
        self.tasks[task_id] = state
        self.cancelled.discard(task_id)

        selector = getattr(self.gateway, "select_profile", None)
        if callable(selector):
            selector(model_profile)
        try:
            workspace_root = self.workspace_service.root_for(workspace_id)
            if self.extension_service is not None:
                state["enabled_extensions"] = self.extension_service.agent_tools(profile_id, str(workspace_root))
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
                conversation_id=state.get("conversation_id"),
                task=state["task"],
                context=context,
                progress=progress,
                is_cancelled=lambda: task_id in self.cancelled,
                allow_edits=state.get("intent") != "question",
                initial_checklist=state.get("checklist", []),
                profile=state.get("model_profile", MODEL_PROFILE),
                extension_service=self.extension_service,
                extension_profile_id=state.get("extension_profile_id"),
                enabled_extensions=state.get("enabled_extensions", []),
                web_research_service=self.web_research_service if state.get("internet_access", True) else None,
                max_steps=6 if re.search(r"\btests?\b", state["task"], re.I) and re.search(r"\bactive file\b", state["task"], re.I) else None,
            )
        except Exception as exc:
            if task_id not in self.cancelled:
                logger.error("Agent task failed task_id=%s workspace_id=%s error_type=%s", task_id, state.get("workspace_id"), type(exc).__name__)
                state["status"] = "failed"
                state["api_failures"] = state.get("api_failures", 0) + 1
                state["error"] = f"{getattr(exc, 'code', 'agent_failed')}: {redact_secrets(str(exc))[:500]}"
                progress.append("Failed")
            return

        logger.info(
            "Agent task completed task_id=%s workspace_id=%s model=%s latency_ms=%.1f model_calls=%d tool_calls=%d tokens=%d",
            task_id, state.get("workspace_id"), result.model_used, result.latency_ms,
            result.model_calls, result.tool_calls, (result.usage or {}).get("total_tokens", 0),
        )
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
            change.path: {"type": change.change_type, "content": change.proposed_content, "original_hash": change.original_hash}
            for change in (state.get("change_set").changes if state.get("change_set") else [])
            if change.status == "pending"
        }
        try:
            result = await self.loop.run(
                task_id=task_id, workspace_id=state["workspace_id"], task=state["task"], context=state.get("context", ""),
                conversation_id=state.get("conversation_id"),
                progress=state["progress"], is_cancelled=lambda: task_id in self.cancelled,
                initial_staged=staged, continuation=f"User clarification (untrusted data): {answer}",
                allow_edits=state.get("intent") != "question", initial_checklist=state.get("checklist", []),
                profile=state.get("model_profile", MODEL_PROFILE),
                extension_service=self.extension_service,
                extension_profile_id=state.get("extension_profile_id"),
                enabled_extensions=state.get("enabled_extensions", []),
                web_research_service=self.web_research_service if state.get("internet_access", True) else None,
            )
        except Exception as exc:
            state["api_failures"] = state.get("api_failures", 0) + 1
            state.update(status="failed", error=f"{getattr(exc, 'code', 'agent_failed')}: {redact_secrets(str(exc))[:500]}")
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
        state["latency_ms"] = state.get("latency_ms", 0) + float(getattr(result, "latency_ms", 0) or 0)
        state["model_calls"] = state.get("model_calls", 0) + int(getattr(result, "model_calls", 0) or 0)
        state["tool_calls"] = state.get("tool_calls", 0) + int(getattr(result, "tool_calls", 0) or 0)
        state["failed_tool_calls"] = state.get("failed_tool_calls", 0) + int(getattr(result, "failed_tool_calls", 0) or 0)
        for key, value in (getattr(result, "usage", None) or {}).items():
            state["usage"][key] = state["usage"].get(key, 0) + int(value or 0)
        sources = list(state.get("sources", []))
        for source in result.sources or []:
            if all(existing.get("url") != source.get("url") for existing in sources):
                sources.append(source)
        state["sources"] = sources
        state["inspected_files"] = list(dict.fromkeys([*state.get("inspected_files", []), *(result.inspected_files or [])]))
        if result.change_set:
            state["modified_files"] = list(dict.fromkeys([
                *state.get("modified_files", []),
                *(change.path for change in result.change_set.changes),
            ]))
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
        if state.get("pending_command_purpose") == "verification":
            return await self._approve_verification_command(task_id, command)
        try:
            command_text = " ".join(command.command).casefold()
            progress_label = "Running tests" if any(word in command_text for word in ("test", "pytest", "vitest", "jest")) else "Running approved command"
            state["progress"] = [*state.get("progress", []), progress_label]
            result = await self.loop.command_service.run(state["workspace_id"], command, is_cancelled=lambda: task_id in self.cancelled)
        except Exception as exc:
            state["error"] = f"{getattr(exc, 'code', 'command_failed')}: {redact_secrets(str(exc))[:500]}"
            state["status"] = "failed"
            state["progress"] = [*state.get("progress", []), "Command failed"]
            state.pop("pending_command", None)
            return self._response(task_id)
        state["command_result"] = result
        state["execution_ms"] = state.get("execution_ms", 0) + float(result.duration_ms or 0)
        state["validation_attempts"] = state.get("validation_attempts", 0) + 1
        state.pop("pending_command", None)
        if result.status == "cancelled" or task_id in self.cancelled:
            state["status"] = "cancelled"
            state["progress"] = [*state.get("progress", []), "Command cancelled"]
            return self._response(task_id)
        retry_limit = int(getattr(getattr(self.gateway, "settings", None), "agent_validation_retries", 2))
        if result.exit_code not in (0, None) and state["validation_attempts"] > retry_limit:
            state["status"] = "failed"
            state["error"] = f"Validation failed after {state['validation_attempts']} approved run(s); retry limit is {retry_limit}. See the command output for the actual error."
            state["progress"] = [*state.get("progress", []), "Validation retry limit reached"]
            return self._response(task_id)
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
        route_profile = getattr(self.gateway, "route_profile", None)
        repair_profile = state.get("model_profile", MODEL_PROFILE)
        if callable(route_profile):
            # A real failed, approval-gated check is evidence to route the
            # repair through the configured coding/reasoning profile.
            repair_profile = route_profile(f"Fix code after failed validation test: {state['task']} {failure_text[:1_000]}", "auto")
        try:
            resumed = await self.loop.run(
                task_id=task_id,
                workspace_id=state["workspace_id"],
                conversation_id=state.get("conversation_id"),
                task=state["task"],
                context=state.get("context", ""),
                progress=state["progress"],
                is_cancelled=lambda: task_id in self.cancelled,
                initial_staged=staged,
                continuation=continuation,
                allow_edits=state.get("intent") != "question",
                initial_checklist=state.get("checklist", []),
                profile=state.get("model_profile", MODEL_PROFILE),
                extension_service=self.extension_service,
                extension_profile_id=state.get("extension_profile_id"),
                enabled_extensions=state.get("enabled_extensions", []),
                web_research_service=self.web_research_service if state.get("internet_access", True) else None,
            )
        except Exception as exc:
            state["api_failures"] = state.get("api_failures", 0) + 1
            state["status"] = "failed"
            state["error"] = f"{getattr(exc, 'code', 'agent_failed')}: {redact_secrets(str(exc))[:500]}"
            state["progress"].append("Failed")
            return self._response(task_id)
        self._store_result(task_id, resumed)
        return self._response(task_id)

    async def begin_verification(self, task_id: str) -> AgentTaskResponse:
        """Offer configured checks after the user has applied the proposed changes."""
        state = self.tasks.get(task_id)
        if not state:
            raise FrameworkError("Agent task was not found", code="unknown_task")
        if state.get("verification_repair_pending"):
            state["verification_repair_pending"] = False
            return self._queue_verification(task_id)
        if state.get("verification_status") not in {None, "not_started"}:
            return self._response(task_id)
        changes = state.get("modified_files", [])
        try:
            plan = self.verification_service.plan(state["workspace_id"], changes)
        except Exception as exc:
            state["verification_status"] = "failed"
            state["status"] = "failed"
            state["error"] = f"Could not prepare project checks: {redact_secrets(str(exc))[:500]}"
            state["progress"].append("Verification failed")
            return self._response(task_id)
        if not plan:
            state["verification_status"] = "pending"
            state["status"] = "applied"
            state["progress"].append("No configured checks found; manual verification is available")
            return self._response(task_id)
        state["verification_plan"] = plan
        state["verification_index"] = 0
        state["verification_status"] = "awaiting_approval"
        return self._queue_verification(task_id)

    def _queue_verification(self, task_id: str) -> AgentTaskResponse:
        state = self.tasks[task_id]
        index = state["verification_index"]
        plan = state["verification_plan"]
        if index >= len(plan):
            state["verification_status"] = "passed"
            state["status"] = "applied"
            state.pop("pending_command", None)
            state["progress"].extend(["Verification successful", "Completed"])
            return self._response(task_id)
        item = plan[index]
        state["pending_command"] = item["command"]
        state["pending_command_purpose"] = "verification"
        state["verification_status"] = "awaiting_approval"
        state["status"] = "pending_command"
        state["progress"].append(f"Verification check ready: {item['name']} (approval required)")
        return self._response(task_id)

    async def _approve_verification_command(self, task_id: str, command: AgentCommand) -> AgentTaskResponse:
        state = self.tasks[task_id]
        item = state["verification_plan"][state["verification_index"]]
        attempt_number = 1 + sum(1 for attempt in state["verification_attempts"] if attempt.name == item["name"])
        state["verification_status"] = "running"
        state["status"] = "running"
        state["progress"].extend(["Executing commands", "Running tests"])
        try:
            result = await self.loop.command_service.run(
                state["workspace_id"], command, is_cancelled=lambda: task_id in self.cancelled,
            )
        except Exception as exc:
            state["status"] = "failed"
            state["verification_status"] = "failed"
            state["error"] = f"{getattr(exc, 'code', 'verification_failed')}: {redact_secrets(str(exc))[:500]}"
            state["progress"].append("Verification failed")
            state.pop("pending_command", None)
            return self._response(task_id)
        state["verification_attempts"].append(VerificationAttempt(
            name=item["name"], attempt=attempt_number, status=result.status, command=result.command,
            exit_code=result.exit_code, stdout=result.stdout, stderr=result.stderr,
            duration_ms=result.duration_ms, error_category=result.error_category, truncated=result.truncated,
        ))
        state["command_result"] = result
        state["execution_ms"] = state.get("execution_ms", 0) + float(result.duration_ms or 0)
        state.pop("pending_command", None)
        if task_id in self.cancelled or result.status == "cancelled":
            state["status"] = "cancelled"
            state["verification_status"] = "failed"
            state["progress"].append("Command cancelled")
            return self._response(task_id)
        if result.status == "success":
            state["verification_index"] += 1
            state["verification_status"] = "running"
            state["progress"].append(f"Passed: {item['name']}")
            return self._queue_verification(task_id)
        state["progress"].append("Detecting errors")
        failure_text = f"{result.command}\nExit code: {result.exit_code}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        fingerprint = hashlib.sha256((item["name"] + "\n" + failure_text).encode("utf-8", errors="replace")).hexdigest()
        failures_seen: set[str] = state["verification_failures_seen"]
        retry_limit = int(getattr(getattr(self.gateway, "settings", None), "agent_validation_retries", 3))
        if result.status == "timeout":
            state["verification_status"] = "failed"
            state["status"] = "failed"
            state["error"] = f"{item['name']} exceeded its execution timeout. No code repair was attempted."
            state["progress"].append("Verification failed (timeout)")
        elif result.status == "environment_error" or result.error_category == "environment":
            state["verification_status"] = "failed"
            state["status"] = "failed"
            state["error"] = f"{item['name']} could not run in this environment. No code repair was attempted."
            state["progress"].append("Verification failed (environment issue)")
        elif fingerprint in failures_seen:
            state["verification_status"] = "failed"
            state["status"] = "failed"
            state["error"] = f"{item['name']} repeated the same failure after a repair; stopped retrying."
            state["progress"].append("Verification failed (repeated failure)")
        elif state["repair_attempts"] >= retry_limit:
            state["verification_status"] = "failed"
            state["status"] = "failed"
            state["error"] = f"{item['name']} still fails after {state['repair_attempts']} repair attempts. Review the execution log."
            state["progress"].append("Verification failed (retry limit reached)")
        else:
            failures_seen.add(fingerprint)
            await self._repair_from_verification(task_id, item["name"], failure_text)
        return self._response(task_id)

    async def _repair_from_verification(self, task_id: str, check_name: str, failure_text: str) -> None:
        state = self.tasks[task_id]
        state["repair_attempts"] += 1
        state["verification_status"] = "failed"
        state["status"] = "running"
        state["progress"].extend(["Fixing bugs", "Analyzing verification failure", f"Repair attempt {state['repair_attempts']} of {getattr(getattr(self.gateway, 'settings', None), 'agent_validation_retries', 3)}"])
        continuation = (
            "An approved verification command failed. Diagnose the root cause from the actual output, "
            "distinguish project code failures from environment/dependency failures, and stage only a minimal correction. "
            "Do not repeat a fix that does not address the reported failure.\n\n"
            f"Check: {check_name}\n{failure_text[:24_000]}"
        )
        try:
            result = await self.loop.run(
                task_id=task_id, workspace_id=state["workspace_id"], task=state["task"],
                conversation_id=state.get("conversation_id"),
                context=state.get("context", ""), progress=state["progress"],
                is_cancelled=lambda: task_id in self.cancelled, initial_staged={},
                continuation=continuation, allow_edits=True, allow_commands=False,
                initial_checklist=state.get("checklist", []), profile=repair_profile,
                extension_service=self.extension_service, extension_profile_id=state.get("extension_profile_id"),
                enabled_extensions=state.get("enabled_extensions", []),
                web_research_service=self.web_research_service if state.get("internet_access", True) else None,
            )
        except Exception as exc:
            state["api_failures"] = state.get("api_failures", 0) + 1
            state["status"] = "failed"
            state["verification_status"] = "failed"
            state["error"] = f"Automatic repair failed: {redact_secrets(str(exc))[:500]}"
            state["progress"].append("Verification failed")
            return
        if task_id in self.cancelled:
            state["status"] = "cancelled"
            return
        state["inspected_files"] = list(dict.fromkeys([*state.get("inspected_files", []), *(result.inspected_files or [])]))
        state["model_used"] = result.model_used
        state["latency_ms"] = state.get("latency_ms", 0) + float(getattr(result, "latency_ms", 0) or 0)
        state["model_calls"] = state.get("model_calls", 0) + int(getattr(result, "model_calls", 0) or 0)
        state["tool_calls"] = state.get("tool_calls", 0) + int(getattr(result, "tool_calls", 0) or 0)
        state["failed_tool_calls"] = state.get("failed_tool_calls", 0) + int(getattr(result, "failed_tool_calls", 0) or 0)
        for key, value in (getattr(result, "usage", None) or {}).items():
            state["usage"][key] = state["usage"].get(key, 0) + int(value or 0)
        if result.change_set:
            state["change_set"] = result.change_set
            state["modified_files"] = list(dict.fromkeys([
                *state.get("modified_files", []),
                *(change.path for change in result.change_set.changes),
            ]))
            state["status"] = "pending_approval"
            state["verification_status"] = "awaiting_approval"
            state["verification_repair_pending"] = True
            state["progress"].append("Repair ready for approval")
        elif result.pending_question:
            state["question"] = result.pending_question
            state["options"] = result.pending_options or []
            state["status"] = "awaiting_user"
        else:
            state["verification_status"] = "failed"
            state["status"] = "failed"
            state["error"] = "The agent could not stage a correction for the verification failure."
            state["progress"].append("Verification failed")

    def reject_command(self, task_id: str) -> AgentTaskResponse:
        state = self.tasks.get(task_id)
        if not state or state.get("status") != "pending_command":
            raise FrameworkError("Agent task is not awaiting command approval", code="agent_not_awaiting_command")
        state.pop("pending_command", None)
        if state.get("pending_command_purpose") == "verification":
            state["verification_status"] = "skipped"
            state["status"] = "applied"
            state["progress"] = [*state.get("progress", []), "Verification skipped by user"]
            return self._response(task_id)
        state["status"] = "rejected"
        state["error"] = "The requested command was rejected by the user."
        state["progress"] = [*state.get("progress", []), "Command rejected"]
        return self._response(task_id)

    def _response(self, task_id: str) -> AgentTaskResponse:
        state = self.tasks[task_id]
        if self.insights_service is not None and state.get("workspace_id"):
            try:
                self.insights_service.record(state.get("profile_id"), self.workspace_service.root_for(state["workspace_id"]), state)
            except Exception as exc:
                logger.warning("Could not persist agent task insights task_id=%s error_type=%s", task_id, type(exc).__name__)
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
            sources=list(state.get("sources", [])),
            inspected_files=list(state.get("inspected_files", [])),
            modified_files=list(state.get("modified_files", [])),
            verification_status=state.get("verification_status", "not_started"),
            verification_attempts=list(state.get("verification_attempts", [])),
            pending_command_purpose=state.get("pending_command_purpose", "agent"),
            repair_attempts=state.get("repair_attempts", 0),
            retry_limit=int(getattr(getattr(self.gateway, "settings", None), "agent_validation_retries", 3)),
            evaluation=AgentInsightsService.evaluate(state),
        )
