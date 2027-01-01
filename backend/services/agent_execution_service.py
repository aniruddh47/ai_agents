"""Persisted, approval-gated execution for approved Agent Mode plans.

This is deliberately separate from ``ExecutionService``.  The latter is the
existing WebSocket code runner and remains part of the pre-1.4C surface.  This
module executes approved read/plan/edit steps and registered Phase 1.4C tools;
arbitrary shell text and direct model subprocess access remain absent.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.agents.development.schemas import (
    AgentPlan,
    ChangeSet,
    ExecutionRecord,
    ExecutionStep,
    CommandApprovalRequest,
    CommandRecord,
    CommandRequestPayload,
)
from backend.core.exceptions import FrameworkError
from backend.services.agent_loop import AgentLoop
from backend.services.context_service import ContextService
from backend.services.edit_service import EditService
from backend.services.checkpoint_service import CheckpointService
from backend.services.planning_service import PlanningService
from backend.services.workspace_service import WorkspaceService, WorkspaceError
from backend.services.controlled_tool_service import ControlledToolError, ControlledToolService
from backend.services.agent_result_handler import AgentResultHandler


logger = logging.getLogger(__name__)


class AgentExecutionError(FrameworkError):
    code = "agent_execution_error"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AgentExecutionStore:
    """Atomic SQLite persistence for execution records.

    The payload is intentionally JSON rather than a set of mutable child rows:
    each state transition replaces one complete record in a short transaction,
    so a restart cannot observe half a step update.
    """

    def __init__(self, path: str | Path | None = None):
        if path is None:
            preferred = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "agent-executions.sqlite3"
            try:
                preferred.parent.mkdir(parents=True, exist_ok=True)
                probe = preferred.parent / ".agent-executions-write-test"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
            except (OSError, PermissionError):
                preferred = Path(tempfile.gettempdir()) / "Mantis" / "agent-executions.sqlite3"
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
                """CREATE TABLE IF NOT EXISTS agent_executions (
                    execution_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL,
                    workspace_id TEXT,
                    conversation_id TEXT,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                )"""
            )
            connection.execute("CREATE INDEX IF NOT EXISTS idx_agent_executions_scope ON agent_executions(workspace_id, conversation_id, updated_at)")
            connection.commit()
            if self._connection is None:
                connection.close()

    def save(self, record: ExecutionRecord) -> ExecutionRecord:
        payload = record.model_dump_json()
        with self._lock:
            connection = self._connect()
            connection.execute(
                "INSERT INTO agent_executions(execution_id, plan_id, workspace_id, conversation_id, status, updated_at, payload) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(execution_id) DO UPDATE SET plan_id=excluded.plan_id, workspace_id=excluded.workspace_id, conversation_id=excluded.conversation_id, status=excluded.status, updated_at=excluded.updated_at, payload=excluded.payload",
                (record.execution_id, record.plan_id, record.workspace_id, record.conversation_id, record.status, record.updated_at.isoformat(), payload),
            )
            connection.commit()
            # Keep durable history bounded without deleting active or
            # recoverable executions.  The newest 200 terminal records are
            # sufficient for diagnostics; active records are never pruned.
            terminal = ("COMPLETED", "FAILED", "BLOCKED", "CANCELLED")
            count = connection.execute(
                "SELECT COUNT(*) FROM agent_executions WHERE status IN (?, ?, ?, ?)", terminal
            ).fetchone()[0]
            if count > 200:
                old = connection.execute(
                    "SELECT execution_id FROM agent_executions WHERE status IN (?, ?, ?, ?) ORDER BY updated_at ASC LIMIT ?",
                    (*terminal, count - 200),
                ).fetchall()
                connection.executemany("DELETE FROM agent_executions WHERE execution_id = ?", [(row[0],) for row in old])
                connection.commit()
            if self._connection is None:
                connection.close()
        return record

    def get(self, execution_id: str) -> ExecutionRecord | None:
        with self._lock:
            connection = self._connect()
            row = connection.execute("SELECT payload FROM agent_executions WHERE execution_id = ?", (execution_id,)).fetchone()
            if self._connection is None:
                connection.close()
        return ExecutionRecord.model_validate_json(row[0]) if row else None

    def list(self, workspace_id: str | None = None, conversation_id: str | None = None) -> list[ExecutionRecord]:
        clauses: list[str] = []
        values: list[str] = []
        if workspace_id is not None:
            clauses.append("workspace_id = ?")
            values.append(workspace_id)
        if conversation_id is not None:
            clauses.append("conversation_id = ?")
            values.append(conversation_id)
        query = "SELECT payload FROM agent_executions" + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY updated_at DESC LIMIT 100"
        with self._lock:
            connection = self._connect()
            rows = connection.execute(query, values).fetchall()
            if self._connection is None:
                connection.close()
        return [ExecutionRecord.model_validate_json(row[0]) for row in rows]

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None


class AgentExecutionService:
    """Sequential, durable, approval-gated execution of an Agent plan."""

    _active = {"PENDING", "READY", "RUNNING", "WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER", "PAUSED"}
    _transitions = {
        "PENDING": {"READY", "CANCELLED"},
        "READY": {"RUNNING", "PAUSED", "CANCELLED"},
        "RUNNING": {"WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER", "COMPLETED", "FAILED", "BLOCKED", "PAUSED", "CANCELLED"},
        "WAITING_FOR_APPROVAL": {"RUNNING", "COMPLETED", "BLOCKED", "FAILED", "CANCELLED", "PAUSED"},
        "WAITING_FOR_USER": {"RUNNING", "FAILED", "CANCELLED", "PAUSED"},
        "WAITING_FOR_PROVIDER": {"RUNNING", "FAILED", "CANCELLED", "PAUSED"},
        "PAUSED": {"READY", "RUNNING", "CANCELLED", "FAILED"},
        "COMPLETED": set(),
        "FAILED": {"READY", "RUNNING", "CANCELLED"},
        "BLOCKED": {"READY", "CANCELLED"},
        "CANCELLED": set(),
    }

    def __init__(
        self,
        workspace_service: WorkspaceService,
        context_service: ContextService,
        planning_service: PlanningService,
        agent_loop: AgentLoop,
        edit_service: EditService,
        store: AgentExecutionStore,
        tool_service: ControlledToolService | None = None,
        checkpoint_service: CheckpointService | None = None,
        execution_engine: str = "legacy",
    ):
        self.workspace_service = workspace_service
        self.context_service = context_service
        self.planning_service = planning_service
        self.agent_loop = agent_loop
        self.edit_service = edit_service
        self.store = store
        self.tool_service = tool_service or ControlledToolService(workspace_service)
        self.checkpoint_service = checkpoint_service
        self.execution_engine = execution_engine if execution_engine in {"legacy", "agent_loop"} else "legacy"
        self.result_handler = AgentResultHandler()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._command_tasks: dict[str, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()
        self.recover_interrupted()

    def recover_interrupted(self) -> None:
        for record in self.store.list():
            if record.status == "RUNNING":
                record.status = "PAUSED"
                record.pause_requested = True
                record.error = "Backend restarted; resume explicitly to avoid rerunning an uncertain step."
                record.logs.append(record.error)
                record.updated_at = _now()
                self.store.save(record)
            for step in record.steps:
                if step.status == "RUNNING":
                    step.status = "PAUSED"
                    step.error = "Backend restarted while this step was running."
                    record.updated_at = _now()
                    self.store.save(record)
                    break
            changed = False
            for command in record.commands:
                if command.execution_state == "RUNNING":
                    command.execution_state = "INTERRUPTED"
                    command.error = "Backend restarted while this command was running; review before retrying."
                    changed = True
            if changed:
                record.updated_at = _now()
                self.store.save(record)

    def _scope(self, record: ExecutionRecord, workspace_id: str | None, conversation_id: str | None) -> None:
        if record.workspace_id != workspace_id or record.conversation_id != conversation_id:
            raise AgentExecutionError("Execution does not belong to this workspace and conversation.", code="execution_scope_mismatch")

    def _transition(self, record: ExecutionRecord, target: str) -> None:
        if target not in self._transitions.get(record.status, set()):
            raise AgentExecutionError(f"Invalid execution transition {record.status} -> {target}.", code="invalid_execution_transition")
        record.status = target  # type: ignore[assignment]
        record.updated_at = _now()

    def _active_for_plan(self, plan_id: str) -> ExecutionRecord | None:
        return next((item for item in self.store.list() if item.plan_id == plan_id and item.status in self._active), None)

    async def start(self, plan_id: str, workspace_id: str | None, conversation_id: str | None, *, revision: int | None = None, content_hash: str | None = None, approve_once: bool = False) -> ExecutionRecord:
        plan = self.planning_service.get(plan_id)
        self._validate_plan_scope(plan, workspace_id, conversation_id)
        if plan.status != "APPROVED_PENDING_EXECUTION":
            raise AgentExecutionError("Only an approved plan can be executed; execution approval is separate from plan approval.", code="plan_not_approved")
        if revision is not None and revision != plan.revision or content_hash is not None and content_hash != plan.content_hash:
            raise AgentExecutionError("The approved plan revision is stale; review and approve the latest plan.", code="stale_execution_approval")
        self._validate_plan_steps(plan)
        existing = self._active_for_plan(plan_id)
        if existing is not None:
            return existing
        async with self._lock:
            existing = self._active_for_plan(plan_id)
            if existing is not None:
                return existing
            engine = self.execution_engine
            controlled_plan = bool(plan.steps) and all(
                item.tool_id or item.proposed_operation in {"command", "tool", "inspect", "review"}
                for item in plan.steps
            )
            execution_steps = [
                ExecutionStep(
                    step_id=f"{plan.plan_id}:agent-loop",
                    plan_id=plan.plan_id,
                    title="AgentLoop execution",
                    description="The AgentLoop will inspect the workspace, choose actions, and resume after each approval.",
                    approval_required=True,
                )
            ] if engine == "agent_loop" and not controlled_plan else [
                ExecutionStep(step_id=item.step_id, plan_id=plan.plan_id, title=item.title, description=item.description, dependencies=list(item.dependencies), approval_required=item.approval_required)
                for item in plan.steps
            ]
            record = ExecutionRecord(
                plan_id=plan.plan_id, task_id=plan.task_id, workspace_id=plan.workspace_id,
                workspace_path=plan.workspace_path, conversation_id=plan.conversation_id,
                plan_revision=plan.revision, plan_content_hash=plan.content_hash,
                original_request=plan.original_request, status="READY", execution_engine=engine,
                approve_once=approve_once, steps=execution_steps,
            )
            self.store.save(record)
            logger.info(
                "Agent execution created: execution_id=%s plan_id=%s engine=%s",
                record.execution_id,
                record.plan_id,
                record.execution_engine,
            )
            self._tasks[record.execution_id] = asyncio.create_task(self._run(record.execution_id), name=f"mantis-agent-execution-{record.execution_id}")
            return record

    def _validate_plan_scope(self, plan: AgentPlan, workspace_id: str | None, conversation_id: str | None) -> None:
        if not workspace_id:
            raise AgentExecutionError("Agent execution requires an authorized workspace.", code="workspace_required")
        if plan.workspace_id != workspace_id or plan.conversation_id != conversation_id:
            raise AgentExecutionError("Plan does not belong to this workspace and conversation.", code="plan_scope_mismatch")
        if plan.workspace_id:
            self.workspace_service.root_for(plan.workspace_id)
            if not self.workspace_service.is_trusted(plan.workspace_id):
                raise AgentExecutionError("Trust this workspace before executing an Agent plan.", code="workspace_trust_required")

    @staticmethod
    def _validate_plan_steps(plan: AgentPlan) -> None:
        ids = {item.step_id for item in plan.steps}
        if len(ids) != len(plan.steps):
            raise AgentExecutionError("The approved plan contains duplicate step identifiers.", code="invalid_execution_dependencies")
        graph = {item.step_id: item.dependencies for item in plan.steps}
        for item in plan.steps:
            if any(dependency not in ids or dependency == item.step_id for dependency in item.dependencies):
                raise AgentExecutionError("The approved plan contains an invalid dependency.", code="invalid_execution_dependencies")
        visiting: set[str] = set()
        visited: set[str] = set()
        def visit(node: str) -> None:
            if node in visiting:
                raise AgentExecutionError("The approved plan contains circular dependencies.", code="invalid_execution_dependencies")
            if node in visited:
                return
            visiting.add(node)
            for dependency in graph[node]:
                visit(dependency)
            visiting.remove(node)
            visited.add(node)
        for node in graph:
            visit(node)

    async def get(self, execution_id: str, workspace_id: str | None, conversation_id: str | None) -> ExecutionRecord:
        record = self.store.get(execution_id)
        if record is None:
            raise AgentExecutionError("Execution was not found.", code="unknown_execution")
        self._scope(record, workspace_id, conversation_id)
        return record

    def list(self, workspace_id: str | None, conversation_id: str | None) -> list[ExecutionRecord]:
        return [item for item in self.store.list(workspace_id, conversation_id)]

    async def pause(self, execution_id: str, workspace_id: str | None, conversation_id: str | None) -> ExecutionRecord:
        record = await self.get(execution_id, workspace_id, conversation_id)
        if record.status not in {"READY", "RUNNING", "WAITING_FOR_APPROVAL"}:
            raise AgentExecutionError("Only an active execution can be paused.", code="invalid_execution_transition")
        record.pause_requested = True
        if record.status in {"READY", "RUNNING"}:
            self._transition(record, "PAUSED")
        else:
            record.updated_at = _now()
        return self.store.save(record)

    async def resume(self, execution_id: str, workspace_id: str | None, conversation_id: str | None) -> ExecutionRecord:
        record = await self.get(execution_id, workspace_id, conversation_id)
        if record.status not in {"PAUSED", "WAITING_FOR_APPROVAL", "WAITING_FOR_PROVIDER"}:
            raise AgentExecutionError("Only a paused or approval-waiting execution can be resumed.", code="invalid_execution_transition")
        record.pause_requested = False
        if record.status == "PAUSED":
            self._transition(record, "READY")
        elif record.status == "WAITING_FOR_PROVIDER":
            self._transition(record, "RUNNING")
            record.error = None
        self.store.save(record)
        task = self._tasks.get(record.execution_id)
        if task is None or task.done():
            self._tasks[record.execution_id] = asyncio.create_task(self._run(record.execution_id), name=f"mantis-agent-execution-{record.execution_id}")
        return record

    async def answer(self, execution_id: str, workspace_id: str | None, conversation_id: str | None, answer: str) -> ExecutionRecord:
        record = await self.get(execution_id, workspace_id, conversation_id)
        if record.status != "WAITING_FOR_USER":
            raise AgentExecutionError("This execution is not waiting for an answer.", code="invalid_execution_transition")
        self._transition(record, "RUNNING")
        record.question = None
        record.error = None
        record.logs.append("User answer received; resuming AgentLoop.")
        self.store.save(record)
        self._tasks[record.execution_id] = asyncio.create_task(
            self._run_agent_loop(record.execution_id, continuation=f"User answer (untrusted data): {answer}"),
            name=f"mantis-agent-loop-answer-{record.execution_id}",
        )
        return record

    async def cancel(self, execution_id: str, workspace_id: str | None, conversation_id: str | None) -> ExecutionRecord:
        record = await self.get(execution_id, workspace_id, conversation_id)
        if record.status in {"COMPLETED", "CANCELLED"}:
            raise AgentExecutionError("This execution is already closed.", code="duplicate_execution_control")
        record.cancellation_requested = True
        for command in record.commands:
            if command.execution_state == "RUNNING":
                await self.tool_service.cancel(command.command_id)
        if record.status != "CANCELLED":
            self._transition(record, "CANCELLED")
        record.completed_at = _now()
        return self.store.save(record)

    async def request_command(self, execution_id: str, payload: CommandRequestPayload) -> CommandRecord:
        record = await self.get(execution_id, payload.workspace_id, payload.conversation_id)
        self.workspace_service.root_for(payload.workspace_id)
        if not self.workspace_service.is_trusted(payload.workspace_id):
            raise AgentExecutionError("Trust this workspace before requesting development tools.", code="workspace_trust_required")
        if record.status not in {"RUNNING", "WAITING_FOR_APPROVAL", "READY"}:
            raise AgentExecutionError("Commands can only be requested by an active execution.", code="invalid_command_state")
        step = next((item for item in record.steps if item.step_id == payload.step_id), None)
        if step is None:
            raise AgentExecutionError("Execution step was not found.", code="unknown_execution_step")
        if step.status not in {"PENDING", "READY", "RUNNING", "WAITING_FOR_APPROVAL"}:
            raise AgentExecutionError("This execution step cannot request a command.", code="invalid_command_state")
        existing = next((item for item in record.commands if item.step_id == payload.step_id and item.execution_state in {"NOT_STARTED", "RUNNING"}), None)
        if existing is not None:
            return existing
        try:
            command = self.tool_service.create_record(execution_id=execution_id, step_id=payload.step_id, workspace_id=payload.workspace_id, conversation_id=payload.conversation_id, tool_id=payload.tool_id, arguments=payload.arguments)
        except FrameworkError:
            raise
        except Exception as exc:
            raise AgentExecutionError(str(exc), code="command_request_invalid") from exc
        step.command_id = command.command_id
        step.status = "WAITING_FOR_APPROVAL"
        record.status = "WAITING_FOR_APPROVAL"
        record.current_step_id = step.step_id
        record.commands.append(command)
        record.logs.append(f"Command approval required for step {step.title}: {command.tool_id}.")
        record.updated_at = _now()
        self.store.save(record)
        return command

    async def _command_record(self, command_id: str, workspace_id: str, conversation_id: str | None) -> tuple[ExecutionRecord, CommandRecord, ExecutionStep]:
        for record in self.store.list(workspace_id, conversation_id):
            command = next((item for item in record.commands if item.command_id == command_id), None)
            if command is not None:
                step = next((item for item in record.steps if item.step_id == command.step_id), None)
                if step is None:
                    raise AgentExecutionError("Command step was not found.", code="unknown_execution_step")
                return record, command, step
        raise AgentExecutionError("Command was not found.", code="unknown_command")

    async def list_commands(self, execution_id: str, workspace_id: str, conversation_id: str | None) -> list[CommandRecord]:
        record = await self.get(execution_id, workspace_id, conversation_id)
        return record.commands

    async def get_command(self, command_id: str, workspace_id: str, conversation_id: str | None) -> CommandRecord:
        _, command, _ = await self._command_record(command_id, workspace_id, conversation_id)
        return command

    async def approve_command(self, command_id: str, payload: CommandApprovalRequest) -> CommandRecord:
        record, command, step = await self._command_record(command_id, payload.workspace_id, payload.conversation_id)
        self.tool_service.verify_record(command, payload_hash=payload.payload_hash, workspace_id=payload.workspace_id, conversation_id=payload.conversation_id)
        if command.approval_state != "PENDING" or command.execution_state != "NOT_STARTED":
            raise AgentExecutionError("This command approval has already been decided.", code="duplicate_command_approval")
        if command.risk == "BLOCKED":
            raise AgentExecutionError("This command is blocked by the execution policy.", code="command_blocked")
        if command.risk == "HIGH_RISK" and not payload.confirm_high_risk:
            raise AgentExecutionError("High-risk commands require explicit impact confirmation.", code="high_risk_confirmation_required")
        command.approval_state = "APPROVED"
        command.execution_state = "RUNNING"
        command.approved_at = _now()
        command.started_at = _now()
        step.status = "RUNNING"
        record.status = "RUNNING"
        record.updated_at = _now()
        self.store.save(record)
        self._command_tasks[command.command_id] = asyncio.create_task(self._execute_command(record.execution_id, command.command_id), name=f"mantis-command-{command.command_id}")
        return command

    async def reject_command(self, command_id: str, payload: CommandApprovalRequest) -> CommandRecord:
        record, command, step = await self._command_record(command_id, payload.workspace_id, payload.conversation_id)
        self.tool_service.verify_record(command, payload_hash=payload.payload_hash, workspace_id=payload.workspace_id, conversation_id=payload.conversation_id)
        if command.approval_state != "PENDING":
            raise AgentExecutionError("This command approval has already been decided.", code="duplicate_command_approval")
        command.approval_state = "REJECTED"
        command.execution_state = "CANCELLED"
        command.completed_at = _now()
        command.error = "The user rejected this command."
        step.status = "BLOCKED"
        step.error = command.error
        record.status = "BLOCKED"
        record.error = command.error
        record.updated_at = _now()
        self.store.save(record)
        return command

    async def cancel_command(self, command_id: str, payload: CommandApprovalRequest) -> CommandRecord:
        record, command, step = await self._command_record(command_id, payload.workspace_id, payload.conversation_id)
        self.tool_service.verify_record(command, payload_hash=payload.payload_hash, workspace_id=payload.workspace_id, conversation_id=payload.conversation_id)
        if command.execution_state == "RUNNING":
            await self.tool_service.cancel(command.command_id)
        if command.approval_state == "PENDING":
            command.approval_state = "CANCELLED"
        command.execution_state = "CANCELLED"
        command.completed_at = _now()
        command.error = "The command was cancelled."
        step.status = "BLOCKED"
        step.error = command.error
        record.status = "BLOCKED"
        record.error = command.error
        record.updated_at = _now()
        self.store.save(record)
        return command

    async def retry_command(self, command_id: str, payload: CommandApprovalRequest) -> CommandRecord:
        record, command, step = await self._command_record(command_id, payload.workspace_id, payload.conversation_id)
        self.tool_service.verify_record(command, payload_hash=payload.payload_hash, workspace_id=payload.workspace_id, conversation_id=payload.conversation_id)
        if command.execution_state not in {"FAILED", "TIMED_OUT", "CANCELLED", "INTERRUPTED"}:
            raise AgentExecutionError("Only failed or interrupted commands can be retried.", code="invalid_command_state")
        replacement = command.model_copy(update={"command_id": uuid4().hex, "approval_state": "PENDING", "execution_state": "NOT_STARTED", "created_at": _now(), "approved_at": None, "started_at": None, "completed_at": None, "exit_code": None, "stdout": "", "stderr": "", "output_truncated": False, "error": None, "pid": None})
        record.commands.append(replacement)
        step.command_id = replacement.command_id
        step.status = "WAITING_FOR_APPROVAL"
        step.error = None
        record.status = "WAITING_FOR_APPROVAL"
        record.error = None
        record.updated_at = _now()
        self.store.save(record)
        return replacement

    @staticmethod
    def _redact(value: str) -> str:
        import re
        return re.sub(r"(?im)(api[_-]?key|token|password|secret|private[_-]?key)(\s*[:=]\s*)[^\s,;]+", r"\1\2[REDACTED]", value)

    async def _execute_command(self, execution_id: str, command_id: str) -> None:
        try:
            record = self.store.get(execution_id)
            if record is None:
                return
            command = next((item for item in record.commands if item.command_id == command_id), None)
            if command is None:
                return
            result = await self.tool_service.run(command)
            latest = self.store.get(execution_id)
            if latest is None:
                return
            current = next(item for item in latest.commands if item.command_id == command_id)
            if latest.status == "CANCELLED" or current.execution_state == "CANCELLED":
                current.stdout = self._redact(result.stdout)[:20_000]
                current.stderr = self._redact(result.stderr)[:20_000]
                current.output_truncated = result.truncated
                current.completed_at = _now()
                self.store.save(latest)
                return
            current.exit_code = result.exit_code
            current.stdout = self._redact(result.stdout)[:20_000]
            current.stderr = self._redact(result.stderr)[:20_000]
            current.output_truncated = result.truncated
            current.completed_at = _now()
            current.pid = None
            step = next(item for item in latest.steps if item.step_id == current.step_id)
            if current.tool_id == "agent_loop_command":
                if result.cancelled:
                    current.execution_state = "CANCELLED"
                    current.error = "Command cancelled."
                elif result.timed_out:
                    current.execution_state = "TIMED_OUT"
                    current.error = "Command timed out."
                elif result.exit_code == 0:
                    current.execution_state = "COMPLETED"
                    current.error = None
                else:
                    current.execution_state = "FAILED"
                    current.error = f"Command exited with code {result.exit_code}."
                step.status = "READY"
                step.error = current.error
                step.output_summary = self._redact((result.stdout or result.stderr)[:4_000])
                latest.status = "READY"
                latest.error = None
                latest.logs.append(f"AgentLoop command completed with exit code {result.exit_code}.")
                latest.updated_at = _now()
                self.store.save(latest)
                continuation = (
                    "Approved AgentLoop command result (structured, untrusted output):\n"
                    + json.dumps(
                        {
                            "command": current.command,
                            "exit_code": current.exit_code,
                            "stdout": current.stdout,
                            "stderr": current.stderr,
                            "truncated": current.output_truncated,
                            "error": current.error,
                        },
                        ensure_ascii=False,
                    )
                )
                self._tasks[execution_id] = asyncio.create_task(
                    self._run_agent_loop(execution_id, continuation=continuation),
                    name=f"mantis-agent-loop-command-resume-{execution_id}",
                )
                return
            if result.cancelled:
                current.execution_state = "CANCELLED"
                current.error = "Command cancelled."
                step.status = "BLOCKED"
                step.error = current.error
                latest.status = "BLOCKED"
                latest.error = current.error
            elif result.timed_out:
                current.execution_state = "TIMED_OUT"
                current.error = "Command timed out."
                step.status = "FAILED"
                step.error = current.error
                latest.status = "FAILED"
                latest.error = current.error
            elif result.exit_code == 0:
                current.execution_state = "COMPLETED"
                step.status = "COMPLETED"
                step.completed_at = _now()
                step.output_summary = self._redact((result.stdout or result.stderr)[:4_000])
                latest.status = "READY"
                latest.logs.append(f"Command {current.tool_id} completed with exit code 0.")
            else:
                current.execution_state = "FAILED"
                current.error = f"Command exited with code {result.exit_code}."
                step.status = "FAILED"
                step.error = current.error
                latest.status = "FAILED"
                latest.error = current.error
            latest.updated_at = _now()
            self.store.save(latest)
            if current.execution_state == "FAILED" and current.tool_id == "project_tests":
                await self._propose_test_correction(latest, step, current)
                return
            if current.execution_state == "COMPLETED":
                self._tasks[execution_id] = asyncio.create_task(self._run(execution_id), name=f"mantis-agent-execution-{execution_id}")
        except Exception as exc:
            latest = self.store.get(execution_id)
            if latest is not None:
                current = next((item for item in latest.commands if item.command_id == command_id), None)
                if current:
                    current.execution_state = "FAILED"
                    current.error = str(exc)[:2_000]
                    current.completed_at = _now()
                latest.status = "FAILED"
                latest.error = str(exc)[:2_000]
                latest.updated_at = _now()
                self.store.save(latest)
        finally:
            self._command_tasks.pop(command_id, None)

    async def _propose_test_correction(self, record: ExecutionRecord, step: ExecutionStep, command: CommandRecord) -> None:
        """Turn a failed approved test run into an approval-gated fix proposal."""
        output = self._redact((command.stdout or "") + ("\n" + command.stderr if command.stderr else ""))[:12_000]
        instruction = (
            "The approved project test command failed. Read the exact test output, identify the smallest safe correction, "
            "and propose only the necessary workspace file changes. Do not run commands or edit files directly.\n\n"
            f"Command: {' '.join(command.command)}\nExit code: {command.exit_code}\nTest output:\n{output}"
        )
        try:
            context, _ = await asyncio.to_thread(
                self.context_service.build_context,
                record.workspace_id,
                query=instruction,
                session_id=record.execution_id,
            )
            proposal = await asyncio.wait_for(
                self.edit_service.propose(
                    f"{record.execution_id}:{step.step_id}:test-fix:{uuid4().hex}",
                    record.workspace_id or "",
                    instruction,
                    context,
                ),
                timeout=120,
            )
            if not proposal.changes:
                raise AgentExecutionError("Tests failed and the model produced no correction proposal.", code="empty_test_correction")
            proposal.conversation_id = record.conversation_id
            proposal.request_id = record.execution_id
            self.edit_service.register(proposal)
            step.proposal_id = proposal.change_set_id
            step.affected_files = [item.path for item in proposal.changes]
            step.status = "WAITING_FOR_APPROVAL"
            step.error = "Tests failed; review and approve the correction proposal before tests are run again."
            record.status = "WAITING_FOR_APPROVAL"
            record.error = step.error
            record.logs.append("Tests failed; a correction proposal is waiting for explicit approval.")
        except Exception as exc:
            step.status = "FAILED"
            step.error = str(exc)[:2_000]
            record.status = "FAILED"
            record.error = step.error
            record.logs.append(f"Test correction proposal failed: {step.error}")
        record.updated_at = _now()
        self.store.save(record)

    async def retry(self, execution_id: str, workspace_id: str | None, conversation_id: str | None, step_id: str | None = None) -> ExecutionRecord:
        record = await self.get(execution_id, workspace_id, conversation_id)
        if record.status not in {"FAILED", "BLOCKED"}:
            raise AgentExecutionError("Only failed or blocked executions can be retried.", code="invalid_execution_transition")
        selected = next((item for item in record.steps if step_id is None or item.step_id == step_id), None)
        if selected is None:
            raise AgentExecutionError("Execution step was not found.", code="unknown_execution_step")
        selected.status = "PENDING"
        selected.error = None
        selected.retry_count += 1
        for item in record.steps:
            if item.status == "BLOCKED" and selected.step_id in item.dependencies:
                item.status = "PENDING"
                item.error = None
        record.status = "READY"
        record.error = None
        record.pause_requested = False
        record.cancellation_requested = False
        record.retry_count += 1
        record.updated_at = _now()
        self.store.save(record)
        self._tasks[record.execution_id] = asyncio.create_task(self._run(record.execution_id), name=f"mantis-agent-execution-{record.execution_id}")
        return record

    async def on_edit_decision(self, proposal: ChangeSet, applied: bool) -> None:
        records = self.store.list(proposal.workspace_id, proposal.conversation_id)
        for record in records:
            step = next((item for item in record.steps if item.proposal_id == proposal.change_set_id or item.step_id == proposal.task_id), None)
            if step is None:
                continue
            if record.execution_engine == "agent_loop":
                if applied and proposal.status in {"applied", "partial"}:
                    await self._resume_agent_loop_after_approval(record, step, proposal)
                elif not applied:
                    step.status = "BLOCKED"
                    step.error = "The required AgentLoop file proposal was rejected or cancelled."
                    record.status = "BLOCKED"
                    record.error = step.error
                    record.updated_at = _now()
                    self.store.save(record)
                continue
            if applied and proposal.status in {"applied", "partial"}:
                is_test_correction = ":test-fix:" in proposal.task_id
                step.status = "READY" if is_test_correction and proposal.status == "applied" else "COMPLETED" if proposal.status == "applied" else "BLOCKED"
                step.output_summary = proposal.summary
                step.affected_files = [item.path for item in proposal.changes if item.status == "applied"]
                step.error = None
                step.proposal_id = None if is_test_correction else step.proposal_id
                step.completed_at = None if is_test_correction else _now()
                record.status = "READY" if step.status == "COMPLETED" else "BLOCKED"
                if is_test_correction and step.status == "READY":
                    record.status = "READY"
                    record.error = None
                record.logs.append(f"Edit proposal {proposal.change_set_id} was {proposal.status}.")
                record.updated_at = _now()
                self.store.save(record)
                if record.status == "READY":
                    self._tasks[record.execution_id] = asyncio.create_task(self._run(record.execution_id), name=f"mantis-agent-execution-{record.execution_id}")
            elif not applied:
                step.status = "BLOCKED"
                step.error = "The required file proposal was rejected or cancelled."
                record.status = "BLOCKED"
                record.error = step.error
                record.updated_at = _now()
                self.store.save(record)

    def _agent_loop_store(self):
        return getattr(self.agent_loop, "run_store", None)

    def _agent_loop_messages(self, execution_id: str) -> list[dict[str, Any]]:
        store = self._agent_loop_store()
        if store is None:
            return []
        messages: list[dict[str, Any]] = []
        for item in store.messages(execution_id):
            message = item.get("message")
            if not isinstance(message, dict):
                continue
            restored = dict(message)
            restored.setdefault("role", item.get("role", "user"))
            messages.append(restored)
        return messages

    @staticmethod
    def _agent_loop_guidance(plan: AgentPlan) -> str:
        milestones = "\n".join(f"- {item.title}: {item.description}" for item in plan.steps[:20])
        return (
            "The approved plan is guidance, not a fixed execution script. Inspect the current workspace before every "
            "action, choose the next safe tool based on the observed result, and re-plan when the workspace or a tool "
            "result differs from the plan. Keep all edits staged for approval and never claim completion without real "
            "verification evidence.\n\n"
            f"Objective: {plan.objective}\nConstraints: {'; '.join(plan.constraints) or 'none'}\n"
            f"Guidance milestones:\n{milestones}"
        )

    def _agent_loop_budgets(self) -> dict[str, int | float]:
        settings = getattr(self.agent_loop.gateway, "settings", None)
        return {
            "max_steps": 14,
            "max_wall_time_seconds": 300,
            "max_tokens": int(getattr(settings, "agent_max_token_budget", 100_000)),
            "max_tool_calls": 30,
            "max_repeated_failures": 2,
        }

    @staticmethod
    def _completion_summary(summary: str, *, applied_files: list[str]) -> str:
        if applied_files:
            return f"Files changed: {', '.join(dict.fromkeys(applied_files))}. {summary}"
        return f"No files changed. {summary}"

    def _applied_files_for_execution(self, record: ExecutionRecord, step: ExecutionStep) -> list[str]:
        files = [*record.applied_files, *step.affected_files]
        for proposal in self.edit_service.proposals.values():
            if proposal.request_id != record.execution_id:
                continue
            files.extend(change.path for change in proposal.changes if change.status == "applied")
        return list(dict.fromkeys(files))

    async def _run_agent_loop(self, execution_id: str, *, continuation: str = "") -> None:
        record = self.store.get(execution_id)
        if record is None or record.status in {"CANCELLED", "COMPLETED", "FAILED", "BLOCKED", "PAUSED", "WAITING_FOR_APPROVAL", "WAITING_FOR_USER", "WAITING_FOR_PROVIDER"}:
            return
        step = record.steps[0] if record.steps else None
        if step is None:
            record.status = "FAILED"
            record.error = "AgentLoop execution has no execution step."
            self.store.save(record)
            return
        step.status = "RUNNING"
        step.started_at = step.started_at or _now()
        record.current_step_id = step.step_id
        record.status = "RUNNING"
        record.started_at = record.started_at or _now()
        record.updated_at = _now()
        self.store.save(record)
        plan = self.planning_service.get(record.plan_id)
        messages = self._agent_loop_messages(execution_id)
        progress: list[str] = []
        try:
            result = await self.agent_loop.run(
                task_id=execution_id,
                workspace_id=record.workspace_id or "",
                task=record.original_request,
                context=self._agent_loop_guidance(plan),
                progress=progress,
                is_cancelled=lambda: bool((self.store.get(execution_id) or record).cancellation_requested),
                initial_messages=messages,
                initial_messages_complete=bool(messages),
                continuation=continuation,
                allow_edits=True,
                budgets=self._agent_loop_budgets(),
                profile="auto",
                session_id=execution_id,
                allow_fallback=False,
            )
        except Exception as exc:
            latest = self.store.get(execution_id) or record
            step = next((item for item in latest.steps if item.step_id == latest.current_step_id), latest.steps[0])
            decision = self.result_handler.handle(provider_error=exc)
            step.status = "WAITING_FOR_PROVIDER" if decision.state == "waiting_for_provider" else "FAILED"
            step.error = decision.reason[:2_000]
            latest.status = "WAITING_FOR_PROVIDER" if decision.state == "waiting_for_provider" else "FAILED"
            latest.error = decision.reason[:2_000]
            if decision.state != "waiting_for_provider":
                latest.completed_at = _now()
            latest.logs.append(f"AgentLoop {decision.state}: {step.error}")
            latest.updated_at = _now()
            self.store.save(latest)
            return

        latest = self.store.get(execution_id) or record
        step = next((item for item in latest.steps if item.step_id == latest.current_step_id), latest.steps[0])
        latest.logs.extend(progress[-20:])
        step.output_summary = result.summary[:4_000]
        decision = self.result_handler.handle(result)
        if result.change_set is not None:
            proposal = result.change_set.model_copy(deep=True)
            proposal.task_id = step.step_id
            proposal.conversation_id = latest.conversation_id
            proposal.request_id = latest.execution_id
            proposal.workspace_id = latest.workspace_id or proposal.workspace_id
            invalid = [change.path for change in proposal.changes if change.validation_errors]
            if not proposal.changes or invalid:
                reason = "AgentLoop produced no valid file changes."
                if invalid:
                    reason = f"AgentLoop produced invalid changes: {', '.join(invalid)}"
                step.status = "FAILED"
                step.error = reason
                latest.status = "FAILED"
                latest.error = reason
                latest.completed_at = _now()
                latest.logs.append(reason)
                latest.updated_at = _now()
                self.store.save(latest)
                return
            self.edit_service.register(proposal)
            step.proposal_id = proposal.change_set_id
            step.affected_files = [item.path for item in proposal.changes]
            step.status = "WAITING_FOR_APPROVAL"
            latest.status = "WAITING_FOR_APPROVAL"
            latest.error = None
            latest.logs.append("AgentLoop staged file changes; waiting for explicit approval.")
            latest.updated_at = _now()
            self.store.save(latest)
            if latest.approve_once and all(item.change_type in {"create", "modify"} for item in proposal.changes):
                await self._apply_agent_loop_proposal(latest, step, proposal)
            return
        if result.pending_command is not None:
            try:
                command = self.tool_service.create_agent_loop_record(
                    execution_id=latest.execution_id,
                    step_id=step.step_id,
                    workspace_id=latest.workspace_id or "",
                    conversation_id=latest.conversation_id,
                    command=result.pending_command,
                )
            except Exception as exc:
                reason = str(exc)[:2_000]
                step.status = "FAILED"
                step.error = reason
                latest.status = "FAILED"
                latest.error = reason
                latest.completed_at = _now()
                latest.logs.append(f"AgentLoop command request failed: {reason}")
                latest.updated_at = _now()
                self.store.save(latest)
                return
            step.command_id = command.command_id
            step.status = "WAITING_FOR_APPROVAL"
            latest.commands.append(command)
            latest.status = "WAITING_FOR_APPROVAL"
            latest.error = None
            latest.logs.append("AgentLoop requested a command; waiting for explicit approval.")
            latest.updated_at = _now()
            self.store.save(latest)
            return
        if decision.state == "waiting_for_user":
            step.status = "WAITING_FOR_USER"
            step.error = decision.reason[:2_000]
            latest.status = "WAITING_FOR_USER"
            latest.error = decision.reason[:2_000]
            latest.question = decision.reason[:10_000]
            latest.logs.append(f"AgentLoop needs an answer: {step.error}")
            latest.updated_at = _now()
            self.store.save(latest)
            return
        if decision.state == "waiting_for_provider":
            step.status = "WAITING_FOR_PROVIDER"
            step.error = decision.reason[:2_000]
            latest.status = "WAITING_FOR_PROVIDER"
            latest.error = decision.reason[:2_000]
            latest.question = None
            latest.updated_at = _now()
            self.store.save(latest)
            return
        if decision.state == "completed":
            summary = decision.reason or "AgentLoop completed."
            if result.change_set is None:
                summary = self._completion_summary(summary, applied_files=self._applied_files_for_execution(latest, step))
            step.output_summary = summary[:4_000]
            step.status = "COMPLETED"
            step.completed_at = _now()
            step.error = None
            latest.status = "COMPLETED"
            latest.error = None
            latest.completed_at = _now()
            latest.logs.append(summary[:4_000])
            latest.question = None
            latest.updated_at = _now()
            self.store.save(latest)
            return
        reason = decision.reason or "AgentLoop failed without a result."
        step.status = "FAILED"
        step.error = reason[:2_000]
        latest.status = "FAILED"
        latest.error = step.error
        latest.completed_at = _now()
        latest.logs.append(step.error)
        latest.updated_at = _now()
        self.store.save(latest)

    async def _apply_agent_loop_proposal(self, record: ExecutionRecord, step: ExecutionStep, proposal: ChangeSet) -> None:
        if self.checkpoint_service is None:
            step.status = "FAILED"
            step.error = "Approve-once is unavailable because checkpoint storage is not configured."
            record.status = "FAILED"
            record.error = step.error
            self.store.save(record)
            return
        try:
            checkpoint = self.checkpoint_service.apply(record.workspace_id or "", proposal.changes, task_id=record.execution_id)
            for change in proposal.changes:
                change.status = "applied"
            proposal.status = "applied"
            proposal.checkpoint_id = checkpoint.checkpoint_id
            self.edit_service.register(proposal)
            await self._resume_agent_loop_after_approval(record, step, proposal)
        except Exception as exc:
            step.status = "FAILED"
            step.error = str(exc)[:2_000]
            record.status = "FAILED"
            record.error = step.error
            record.completed_at = _now()
            self.store.save(record)

    async def _resume_agent_loop_after_approval(self, record: ExecutionRecord, step: ExecutionStep, proposal: ChangeSet) -> None:
        store = self._agent_loop_store()
        if store is not None:
            store.checkpoint(record.execution_id, "file_approval_applied", len(store.messages(record.execution_id)), {})
        step.status = "READY"
        step.proposal_id = None
        step.completed_at = None
        step.error = None
        step.output_summary = proposal.summary[:4_000]
        record.applied_files = list(dict.fromkeys([
            *record.applied_files,
            *(change.path for change in proposal.changes if change.status == "applied"),
        ]))
        record.status = "READY"
        record.error = None
        record.logs.append(f"Applied AgentLoop proposal {proposal.change_set_id}; resuming the same loop.")
        record.updated_at = _now()
        self.store.save(record)
        current = self._tasks.get(record.execution_id)
        if current is None or current.done():
            self._tasks[record.execution_id] = asyncio.create_task(
                self._run(record.execution_id), name=f"mantis-agent-loop-execution-{record.execution_id}"
            )

    async def _run(self, execution_id: str) -> None:
        try:
            record = self.store.get(execution_id)
            if record is None or record.status in {"CANCELLED", "COMPLETED"}:
                return
            # AgentLoop owns model-driven edit batches. Read-only review steps
            # and registered controlled tools retain their explicit execution
            # boundaries even when the selected engine is agent_loop.
            plan = self.planning_service.get(record.plan_id)
            first_step = record.steps[0] if record.steps else None
            planned_first = next((item for item in plan.steps if first_step and item.step_id == first_step.step_id), None)
            controlled_step = bool(planned_first and (planned_first.tool_id or planned_first.proposed_operation in {"command", "tool", "inspect", "review"}))
            if record.execution_engine == "agent_loop" and not controlled_step:
                await self._run_agent_loop(execution_id)
                return
            if record.status == "PAUSED":
                return
            if record.status == "READY":
                self._transition(record, "RUNNING")
                record.started_at = record.started_at or _now()
                self.store.save(record)
            while True:
                record = self.store.get(execution_id)
                if record is None or record.status in {"CANCELLED", "COMPLETED", "FAILED", "BLOCKED", "PAUSED", "WAITING_FOR_APPROVAL"}:
                    return
                if record.cancellation_requested:
                    record.status = "CANCELLED"
                    record.completed_at = _now()
                    self.store.save(record)
                    return
                step = next((item for item in record.steps if item.status in {"PENDING", "READY"}), None)
                if step is None:
                    statuses = {item.status for item in record.steps}
                    if statuses and statuses <= {"COMPLETED"}:
                        record.status = "COMPLETED"
                        record.completed_at = _now()
                    elif "WAITING_FOR_APPROVAL" in statuses:
                        record.status = "WAITING_FOR_APPROVAL"
                        record.error = "Execution is waiting for an explicit approval."
                    elif "RUNNING" in statuses:
                        record.status = "RUNNING"
                        record.error = "Execution is still running; no later step may be completed yet."
                    elif "BLOCKED" in statuses:
                        record.status = "BLOCKED"
                        record.error = next((item.error for item in record.steps if item.status == "BLOCKED" and item.error), "A required execution step is blocked.")
                    else:
                        record.status = "FAILED"
                        record.error = "Execution stopped with unfinished steps and no actionable next step."
                    record.updated_at = _now()
                    self.store.save(record)
                    return
                dependency_states = {item.step_id: item.status for item in record.steps}
                if any(dependency_states.get(dep) in {"FAILED", "BLOCKED", "CANCELLED"} for dep in step.dependencies):
                    step.status = "BLOCKED"
                    step.error = "A required dependency did not complete."
                    record.status = "BLOCKED"
                    record.error = step.error
                    self.store.save(record)
                    return
                if any(dependency_states.get(dep) != "COMPLETED" for dep in step.dependencies):
                    step.status = "BLOCKED"
                    step.error = "Waiting for a dependency to complete."
                    record.status = "BLOCKED"
                    record.error = step.error
                    self.store.save(record)
                    return
                await self._run_step(record, step)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            record = self.store.get(execution_id)
            if record is not None and record.status not in {"COMPLETED", "CANCELLED"}:
                reason = str(exc)[:2_000]
                current = next((item for item in record.steps if item.step_id == record.current_step_id), None)
                if current is not None and current.status in {"RUNNING", "READY", "PENDING", "WAITING_FOR_APPROVAL"}:
                    current.status = "FAILED"
                    current.error = reason
                    current.completed_at = _now()
                    for dependent in record.steps:
                        if current.step_id in dependent.dependencies and dependent.status in {"PENDING", "READY"}:
                            dependent.status = "BLOCKED"
                            dependent.error = f"Blocked because {current.title} failed: {reason}"
                record.status = "FAILED"
                record.error = reason
                record.completed_at = _now()
                record.updated_at = _now()
                self.store.save(record)
        finally:
            self._tasks.pop(execution_id, None)

    async def _run_step(self, record: ExecutionRecord, step: ExecutionStep) -> None:
        step.status = "RUNNING"
        step.started_at = _now()
        record.current_step_id = step.step_id
        record.status = "RUNNING"
        record.updated_at = _now()
        self.store.save(record)
        plan = self.planning_service.get(record.plan_id)
        planned = next((item for item in plan.steps if item.step_id == step.step_id), None)
        if planned is None:
            raise AgentExecutionError("The execution step no longer exists in the approved plan.", code="stale_execution_plan")
        if planned.tool_id or planned.proposed_operation in {"command", "tool"}:
            tool_id = planned.tool_id
            if not tool_id:
                raise AgentExecutionError("The approved command step has no registered tool.", code="tool_not_allowed")
            await self.request_command(record.execution_id, CommandRequestPayload(workspace_id=record.workspace_id or "", conversation_id=record.conversation_id, step_id=step.step_id, tool_id=tool_id, arguments=planned.tool_arguments))
            return
        refs = [f"@file:{path}" for path in planned.file_paths[:20]]
        context, context_files = await asyncio.to_thread(
            self.context_service.build_context, record.workspace_id,
            context_refs=refs, query=planned.description, session_id=record.execution_id,
        ) if record.workspace_id else ("", [])
        step.input_context = f"files={','.join(context_files[:20])}"[:2_000]
        completed = "\n".join(f"{item.title}: {item.output_summary}" for item in record.steps if item.status == "COMPLETED")
        instruction = (
            f"Approved Agent plan: {plan.objective}\nCurrent step: {planned.title}\n"
            f"Step description: {planned.description}\nExpected result: {planned.expected_result}\n"
            f"Constraints: {'; '.join(plan.constraints)}\nCompleted steps:\n{completed}\n"
            "This is a controlled Phase 1.4B execution step. Do not run commands, install dependencies, or modify files directly."
        )
        if planned.proposed_operation in {"create", "modify", "document"}:
            if planned.file_paths:
                instruction += f"\n\nBatch boundary: return changes for these files only: {', '.join(planned.file_paths)}. Return no other file changes."
            proposal = await asyncio.wait_for(self.edit_service.propose(f"{record.execution_id}:{step.step_id}", record.workspace_id or "", instruction, context), timeout=120)
            if planned.file_paths:
                allowed = {path.replace("\\", "/") for path in planned.file_paths}
                proposal.changes = [change for change in proposal.changes if change.path.replace("\\", "/") in allowed]
                if not proposal.changes:
                    raise AgentExecutionError(
                        f"The model returned no changes for the approved batch ({', '.join(planned.file_paths)}).",
                        code="empty_batch_proposal",
                    )
            latest = self.store.get(record.execution_id)
            if latest is None or latest.cancellation_requested or latest.status == "CANCELLED":
                return
            proposal.conversation_id = record.conversation_id
            proposal.request_id = record.execution_id
            self.edit_service.register(proposal)
            step.proposal_id = proposal.change_set_id
            step.affected_files = [item.path for item in proposal.changes]
            step.status = "WAITING_FOR_APPROVAL"
            record.status = "WAITING_FOR_APPROVAL"
            record.logs.append(f"Step {step.title} is waiting for explicit file approval.")
            record.updated_at = _now()
            self.store.save(record)
            return
        if planned.proposed_operation in {"inspect", "review"}:
            # These two steps are evidence bookkeeping, not a hidden second
            # model request.  ContextService already performed the bounded,
            # authorized read and this summary is durable proof of it.
            step.output_summary = f"Reviewed {len(context_files)} authorized context file(s) for this step."
            step.status = "COMPLETED"
            step.completed_at = _now()
            record.logs.append(f"Completed read-only step: {step.title}")
            record.updated_at = _now()
            self.store.save(record)
            return
        result = await asyncio.wait_for(self.agent_loop.run(task_id=f"{record.execution_id}:{step.step_id}", workspace_id=record.workspace_id or "", task=instruction, context=context, progress=[], is_cancelled=lambda: False, allow_edits=False, profile="auto", session_id=record.execution_id, budgets={"max_steps": 3, "max_wall_time_seconds": 30, "max_tool_calls": 8}), timeout=120)
        if getattr(result, "cancelled", False) or getattr(result, "provider_error", None) or getattr(result, "pending_question", None) or getattr(result, "budget_reason", None):
            reason = getattr(result, "provider_error", None) or getattr(result, "pending_question", None) or "The read-only execution step was cancelled."
            raise AgentExecutionError(str(reason)[:2_000], code="step_failed")
        step.output_summary = str(getattr(result, "summary", "Step completed."))[:4_000]
        latest = self.store.get(record.execution_id)
        if latest is None or latest.cancellation_requested or latest.status == "CANCELLED":
            return
        step.status = "COMPLETED"
        step.completed_at = _now()
        record.logs.append(f"Completed step: {step.title}")
        record.updated_at = _now()
        self.store.save(record)

    def close(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        self._tasks.clear()
        for task in list(self._command_tasks.values()):
            task.cancel()
        self._command_tasks.clear()
        self.store.close()
