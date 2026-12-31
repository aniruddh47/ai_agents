"""Phase 1.4C controlled development-tool registry.

Only registered tools can create command records.  The service deliberately
does not accept arbitrary shell text; command approval is performed against a
canonical representation produced here and persisted with the execution.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.agents.development.schemas import AgentCommand, AgentCommandResult, CommandRecord, CommandRisk
from backend.services.agent_command_service import AgentCommandError, AgentCommandService
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class ControlledToolError(AgentCommandError):
    code = "controlled_tool_error"


@dataclass(frozen=True)
class ToolSpec:
    tool_id: str
    description: str
    risk: CommandRisk
    timeout_seconds: float
    can_modify_files: bool
    expected_effects: str


class ControlledToolService:
    """Build, validate and execute a small, auditable tool registry."""

    def __init__(self, workspace_service: WorkspaceService, command_service: AgentCommandService | None = None):
        self.workspace_service = workspace_service
        self.command_service = command_service or AgentCommandService(workspace_service)
        self._tools: dict[str, ToolSpec] = {
            "git_status": ToolSpec("git_status", "Inspect workspace Git status.", "READ_ONLY", 30, False, "Reads Git metadata only."),
            "git_diff": ToolSpec("git_diff", "Inspect the workspace diff.", "READ_ONLY", 60, False, "Reads Git diff output only."),
            "project_file_list": ToolSpec("project_file_list", "List authorized project files.", "READ_ONLY", 30, False, "Reads bounded workspace metadata only."),
            "project_tests": ToolSpec("project_tests", "Run the detected project test script.", "PROJECT_MUTATION", 120, True, "May create test caches or build artifacts inside the workspace."),
            "typescript_typecheck": ToolSpec("typescript_typecheck", "Run the project TypeScript typecheck script.", "PROJECT_MUTATION", 120, True, "Runs the declared local typecheck script."),
            "production_build": ToolSpec("production_build", "Run the project production build script.", "PROJECT_MUTATION", 180, True, "May create generated build output inside the workspace."),
            "python_compile": ToolSpec("python_compile", "Compile Python files for syntax validation.", "PROJECT_MUTATION", 120, True, "May create Python bytecode caches inside the workspace."),
            "dependency_check": ToolSpec("dependency_check", "Check installed Python dependency consistency.", "READ_ONLY", 60, False, "Reads installed dependency metadata; does not install packages."),
            "run_python_file": ToolSpec("run_python_file", "Run one Python file from the workspace.", "PROJECT_MUTATION", 30, True, "Executes the file's code with your user permissions (not sandboxed)."),
        }

    def list_tools(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def spec(self, tool_id: str) -> ToolSpec:
        try:
            return self._tools[tool_id]
        except KeyError as exc:
            raise ControlledToolError("The requested development tool is not registered.", code="tool_not_allowed") from exc

    def _command_for(self, workspace_id: str, tool_id: str, arguments: dict[str, Any]) -> tuple[list[str], bool]:
        root = self.workspace_service.root_for(workspace_id)
        if tool_id == "git_status":
            return ["git", "status", "--short"], False
        if tool_id == "git_diff":
            command = ["git", "diff", "--no-ext-diff"]
            path = arguments.get("path")
            if path is not None:
                if not isinstance(path, str) or not path:
                    raise ControlledToolError("git_diff path must be a workspace-relative string.", code="invalid_tool_arguments")
                self.workspace_service.safe_path(workspace_id, path)
                command.extend(["--", path])
            return command, False
        if tool_id == "project_file_list":
            return ["mantis", "workspace-file-list"], True
        if tool_id == "run_python_file":
            path = arguments.get("path")
            if set(arguments) != {"path"} or not isinstance(path, str) or path.startswith("-") or not path.lower().endswith(".py"):
                raise ControlledToolError("run_python_file needs one workspace-relative .py path.", code="invalid_tool_arguments")
            if not self.workspace_service.safe_path(workspace_id, path).is_file():
                raise ControlledToolError("The Python file was not found in the workspace.", code="invalid_tool_arguments")
            return ["python", path], False
        if tool_id == "project_tests":
            if (root / "package.json").is_file():
                return ["npm", "test"], False
            # Use the interpreter that owns the managed backend. Resolving a
            # bare `python` through PATH can silently select another install
            # without pytest (or with different project dependencies).
            return [sys.executable, "-m", "pytest"], False
        if tool_id == "typescript_typecheck":
            return ["npm", "run", "typecheck"], False
        if tool_id == "production_build":
            return ["npm", "run", "build"], False
        if tool_id == "python_compile":
            return ["python", "-m", "compileall", "-q", "."], False
        if tool_id == "dependency_check":
            return ["python", "-m", "pip", "check"], False
        raise ControlledToolError("The requested development tool is not registered.", code="tool_not_allowed")

    @staticmethod
    def _hash(*, tool_id: str, arguments: dict[str, Any], command: list[str], cwd: str, timeout_seconds: float) -> str:
        canonical = json.dumps({"tool_id": tool_id, "arguments": arguments, "command": command, "cwd": cwd, "timeout_seconds": timeout_seconds}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _file_digest(self, workspace_id: str, path: str) -> str:
        target = self.workspace_service.safe_path(workspace_id, path)
        if not target.is_file():
            raise ControlledToolError("The Python file was not found in the workspace.", code="command_payload_mismatch")
        return hashlib.sha256(target.read_bytes()).hexdigest()

    def create_record(self, *, execution_id: str, step_id: str, workspace_id: str, conversation_id: str | None, tool_id: str, arguments: dict[str, Any] | None = None, command_id: str | None = None) -> CommandRecord:
        spec = self.spec(tool_id)
        arguments = dict(arguments or {})
        command, internal = self._command_for(workspace_id, tool_id, arguments)
        root = self.workspace_service.root_for(workspace_id)
        if not internal:
            validated = self.command_service.validate(workspace_id, command, spec.timeout_seconds)
            command = validated.command
        if tool_id == "run_python_file":
            arguments = {"path": command[1], "sha256": self._file_digest(workspace_id, command[1])}
        payload_hash = self._hash(tool_id=tool_id, arguments=arguments, command=command, cwd=str(root), timeout_seconds=spec.timeout_seconds)
        return CommandRecord(
            command_id=command_id or uuid4().hex,
            execution_id=execution_id,
            step_id=step_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            tool_id=tool_id,
            command=command,
            cwd=str(root),
            expected_effects=spec.expected_effects,
            risk=spec.risk,
            can_modify_files=spec.can_modify_files,
            timeout_seconds=spec.timeout_seconds,
            payload_hash=payload_hash,
        )

    def create_agent_loop_record(
        self,
        *,
        execution_id: str,
        step_id: str,
        workspace_id: str,
        conversation_id: str | None,
        command: AgentCommand,
    ) -> CommandRecord:
        """Persist an AgentLoop command using the normal approval contract."""
        validated = self.command_service.validate(workspace_id, command.command, command.timeout_seconds)
        root = self.workspace_service.root_for(workspace_id)
        return CommandRecord(
            execution_id=execution_id,
            step_id=step_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            tool_id="agent_loop_command",
            command=validated.command,
            cwd=str(root),
            expected_effects="Runs the allowlisted command requested by AgentLoop.",
            risk=validated.risk,
            can_modify_files=validated.can_modify_files,
            timeout_seconds=validated.timeout_seconds,
            payload_hash=validated.approval_key,
        )

    def verify_record(self, record: CommandRecord, *, payload_hash: str, workspace_id: str, conversation_id: str | None) -> None:
        if record.workspace_id != workspace_id or record.conversation_id != conversation_id:
            raise ControlledToolError("Command does not belong to this workspace and conversation.", code="command_scope_mismatch")
        if record.payload_hash != payload_hash:
            raise ControlledToolError("Command approval does not match the exact requested command.", code="command_payload_mismatch")
        root = self.workspace_service.root_for(workspace_id)
        if not self.workspace_service.is_trusted(workspace_id):
            raise ControlledToolError("Trust this workspace before running development tools.", code="workspace_trust_required")
        if str(root) != record.cwd:
            raise ControlledToolError("Command working directory no longer matches the workspace.", code="workspace_mismatch")
        if record.tool_id == "agent_loop_command":
            validated = self.command_service.validate(workspace_id, record.command, record.timeout_seconds)
            if validated.approval_key != record.payload_hash:
                raise ControlledToolError("The AgentLoop command changed after it was requested.", code="command_payload_mismatch")
            return
        self.spec(record.tool_id)

    async def run(self, record: CommandRecord) -> AgentCommandResult:
        self.workspace_service.root_for(record.workspace_id)
        if record.tool_id == "agent_loop_command":
            command = AgentCommand(
                command=record.command,
                cwd=record.cwd,
                timeout_seconds=record.timeout_seconds,
                approval_key=record.payload_hash,
                risk=record.risk,
                tool_id=record.tool_id,
                expected_effects=record.expected_effects,
                can_modify_files=record.can_modify_files,
            )
            return await self.command_service.run(record.workspace_id, command, request_id=record.command_id)
        if record.tool_id == "project_file_list":
            files = await __import__("asyncio").to_thread(self.workspace_service.list_files, record.workspace_id, max_files=5000, max_duration_seconds=5, max_total_bytes=20_000_000)
            output = "\n".join(item.path for item in files)
            return AgentCommandResult(command=record.command, exit_code=0, stdout=output[:20_000], stderr="", duration_ms=0, truncated=len(output) > 20_000)
        if record.tool_id == "run_python_file":
            # The approval covers the file content, so a later edit needs a new approval.
            arguments = {"path": record.command[1], "sha256": self._file_digest(record.workspace_id, record.command[1])}
            current = self._hash(tool_id=record.tool_id, arguments=arguments, command=record.command, cwd=record.cwd, timeout_seconds=self.spec(record.tool_id).timeout_seconds)
            if current != record.payload_hash:
                raise ControlledToolError("The file changed after it was approved. Request the run again.", code="command_payload_mismatch")
        command = AgentCommand(command=record.command, cwd=record.cwd, timeout_seconds=record.timeout_seconds, approval_key=record.payload_hash, risk=record.risk, tool_id=record.tool_id, expected_effects=record.expected_effects, can_modify_files=record.can_modify_files)
        return await self.command_service.run(record.workspace_id, command, request_id=record.command_id)

    async def cancel(self, command_id: str) -> bool:
        return await self.command_service.cancel(command_id)

