"""Explicit-approval command policy for Mantis Agent Mode."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import signal
import shutil
import subprocess
from time import perf_counter
from pathlib import Path
from typing import Any

from backend.agents.development.schemas import AgentCommand, AgentCommandResult
from backend.core.security import redact_secrets
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class AgentCommandError(WorkspaceError):
    code = "agent_command_rejected"


class AgentCommandService:
    max_output_chars = 20_000

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    def validate(self, workspace_id: str, command: list[str], timeout_seconds: float = 30, *, cwd: str = "") -> AgentCommand:
        if not isinstance(timeout_seconds, (int, float)) or not math.isfinite(float(timeout_seconds)) or not 1 <= float(timeout_seconds) <= 60:
            raise AgentCommandError("Command timeout must be between 1 and 60 seconds", code="invalid_command")
        if not isinstance(command, list) or not command or len(command) > 20 or any(not isinstance(item, str) or not item or "\x00" in item for item in command):
            raise AgentCommandError("Command must be a non-empty argument array", code="invalid_command")
        normalized = [item.strip() for item in command]
        executable = os.path.basename(normalized[0]).lower()
        for suffix in (".cmd", ".exe", ".bat"):
            if executable.endswith(suffix):
                executable = executable[:-len(suffix)]
        allowed = {"pytest", "python", "py", "npm", "node", "tsc", "ruff", "mypy", "pnpm", "yarn", "bun"}
        if executable not in allowed:
            raise AgentCommandError("This command is not allowlisted for Agent Mode", code="command_not_allowed")
        if executable in {"npm", "pnpm", "yarn", "bun"}:
            scripts = {"test", "build", "lint", "typecheck", "check", "format:check"}
            if normalized[1:] == ["test"]:
                pass
            elif len(normalized) == 3 and normalized[1] == "run" and normalized[2] in scripts:
                pass
            else:
                raise AgentCommandError("Only configured test, build, lint, typecheck, check, and format:check package scripts may run", code="command_not_allowed")
        elif executable == "python":
            if len(normalized) >= 3 and normalized[1] == "-m" and normalized[2] != "pytest":
                raise AgentCommandError("Python module execution is limited to pytest", code="command_not_allowed")
            if len(normalized) >= 2 and normalized[1] in {"-c", "-mypy", "-mypy"}:
                raise AgentCommandError("Inline Python execution is not allowed", code="command_not_allowed")
        elif executable == "py" and len(normalized) >= 2 and normalized[1] in {"-c", "-m"} and (len(normalized) < 3 or normalized[2] != "pytest"):
            raise AgentCommandError("The py launcher is limited to pytest or workspace files", code="command_not_allowed")
        elif executable in {"node", "py"}:
            if len(normalized) < 2 or normalized[1].startswith("-"):
                raise AgentCommandError("Only workspace source files may be executed", code="command_not_allowed")
        elif executable in {"tsc", "ruff", "mypy"} and any(item in {"-c", "--config", "--config-file"} for item in normalized[1:]):
            raise AgentCommandError("Configurable command execution is disabled", code="command_not_allowed")
        root = self.workspace_service.root_for(workspace_id)
        working_directory = root
        if cwd:
            try:
                working_directory = self.workspace_service.safe_path(workspace_id, cwd, must_exist=True)
            except WorkspaceError as exc:
                raise AgentCommandError("Command working directory must be inside the workspace", code="path_escape") from exc
            if not working_directory.is_dir():
                raise AgentCommandError("Command working directory must be a folder", code="invalid_command")
        for item in normalized[1:]:
            if item.startswith("-") or item in {"test", "build", "lint", "run", "pytest"}:
                continue
            try:
                candidate = self.workspace_service.safe_path(workspace_id, item)
            except WorkspaceError:
                raise AgentCommandError("Command paths must remain inside the workspace", code="path_escape")
            if self.workspace_service._is_sensitive(candidate):
                raise AgentCommandError("Sensitive files cannot be passed to commands", code="sensitive_file")
            if candidate.exists() and candidate.is_file() and root not in candidate.parents:
                raise AgentCommandError("Command path must remain inside the workspace", code="path_escape")
        approval_key = hashlib.sha256("\x00".join(normalized).encode("utf-8")).hexdigest()
        return AgentCommand(command=normalized, cwd=str(working_directory), timeout_seconds=timeout_seconds, approval_key=approval_key)

    async def run(self, workspace_id: str, command: AgentCommand, *, is_cancelled=lambda: False) -> AgentCommandResult:
        root = self.workspace_service.root_for(workspace_id)
        working_directory = Path(command.cwd).resolve()
        try:
            working_directory.relative_to(root.resolve())
        except ValueError as exc:
            raise AgentCommandError("Command working directory no longer matches the workspace", code="workspace_mismatch") from exc
        if not working_directory.is_dir():
            raise AgentCommandError("Command working directory no longer matches the workspace", code="workspace_mismatch")
        executable = shutil.which(command.command[0]) or shutil.which(f"{command.command[0]}.cmd")
        if not executable and ("/" in command.command[0] or "\\" in command.command[0]):
            candidate = Path(command.command[0])
            if not candidate.is_absolute():
                candidate = working_directory / candidate
            try:
                candidate.resolve().relative_to(root.resolve())
            except ValueError:
                candidate = Path()
            if candidate.is_file():
                executable = str(candidate)
        if not executable:
            return AgentCommandResult(command=command.command, exit_code=None, stdout="", stderr="The requested command is not installed in this environment.", duration_ms=0, status="environment_error", error_category="dependency")
        safe_environment = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATHEXT", "COMSPEC"}
        env = {key: value for key, value in os.environ.items() if key.upper() in safe_environment}
        create_options: dict[str, Any] = {}
        if os.name == "nt":
            create_options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            create_options["start_new_session"] = True
        started = perf_counter()
        try:
            process = await asyncio.create_subprocess_exec(
                executable, *command.command[1:], cwd=working_directory,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env, **create_options,
            )
        except OSError as exc:
            return AgentCommandResult(
                command=command.command, exit_code=None, stdout="",
                stderr=redact_secrets(str(exc))[:1_000],
                duration_ms=(perf_counter() - started) * 1000,
                status="environment_error", error_category="environment",
            )
        stdout_task = asyncio.create_task(self._read_bounded(process.stdout))
        stderr_task = asyncio.create_task(self._read_bounded(process.stderr))
        outcome = "success"
        while process.returncode is None:
            if is_cancelled():
                outcome = "cancelled"
                await self._terminate(process)
                break
            if perf_counter() - started >= command.timeout_seconds:
                outcome = "timeout"
                await self._terminate(process)
                break
            try:
                await asyncio.wait_for(process.wait(), timeout=0.1)
            except asyncio.TimeoutError:
                continue
        try:
            await asyncio.wait_for(process.wait(), timeout=3)
        except asyncio.TimeoutError:
            await self._terminate(process)
        stdout, stdout_truncated = await stdout_task
        stderr, stderr_truncated = await stderr_task
        exit_code = process.returncode
        if outcome == "success" and exit_code != 0:
            outcome = "failed"
        stdout_text = stdout.decode("utf-8", errors="replace")
        stderr_text = stderr.decode("utf-8", errors="replace")
        category = self.classify_failure(outcome, exit_code, stdout_text + "\n" + stderr_text)
        return AgentCommandResult(
            command=command.command, exit_code=exit_code,
            stdout=redact_secrets(stdout_text),
            stderr=redact_secrets(stderr_text),
            duration_ms=(perf_counter() - started) * 1000, truncated=stdout_truncated or stderr_truncated,
            status=outcome, error_category=category,
        )

    async def _read_bounded(self, stream) -> tuple[bytes, bool]:
        chunks: list[bytes] = []
        size = 0
        truncated = False
        while True:
            chunk = await stream.read(8192)
            if not chunk:
                break
            remaining = self.max_output_chars - size
            if remaining > 0:
                chunks.append(chunk[:remaining])
                size += min(len(chunk), remaining)
            if len(chunk) > remaining:
                truncated = True
        return b"".join(chunks), truncated

    @staticmethod
    async def _terminate(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        if os.name == "nt":
            taskkill = shutil.which("taskkill")
            if taskkill:
                try:
                    await asyncio.to_thread(subprocess.run, [taskkill, "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
                except OSError:
                    process.kill()
            else:
                process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                process.kill()
        try:
            await asyncio.wait_for(process.wait(), timeout=3)
        except asyncio.TimeoutError:
            process.kill()

    @staticmethod
    def classify_failure(status: str, exit_code: int | None, output: str) -> str | None:
        if status == "timeout":
            return "timeout"
        if status == "cancelled":
            return "cancelled"
        lowered = output.casefold()
        environment_markers = (
            "no module named", "module not found", "command not found", "is not recognized as an internal",
            "no such file or directory", "missing script", "permission denied", "cannot find module",
            "could not resolve dependency", "failed to install", "docker daemon",
        )
        if any(marker in lowered for marker in environment_markers):
            return "environment"
        if exit_code not in (None, 0):
            return "code"
        return None
