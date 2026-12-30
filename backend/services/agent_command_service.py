"""Explicit-approval command policy for Mantis Agent Mode."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import shutil
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from time import perf_counter

from backend.agents.development.schemas import AgentCommand, AgentCommandResult
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class AgentCommandError(WorkspaceError):
    code = "agent_command_rejected"


class AgentCommandService:
    max_output_chars = 20_000

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service
        self._running: dict[str, asyncio.subprocess.Process] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}

    def validate(self, workspace_id: str, command: list[str], timeout_seconds: float = 30) -> AgentCommand:
        if not isinstance(timeout_seconds, (int, float)) or not math.isfinite(float(timeout_seconds)) or not 1 <= float(timeout_seconds) <= 120:
            raise AgentCommandError("Command timeout must be between 1 and 120 seconds", code="invalid_command")
        if not isinstance(command, list) or not command or len(command) > 20 or any(not isinstance(item, str) or not item or "\x00" in item for item in command):
            raise AgentCommandError("Command must be a non-empty argument array", code="invalid_command")
        normalized = [item.strip() for item in command]
        executable = os.path.basename(normalized[0]).lower()
        if executable.endswith((".cmd", ".exe")):
            executable = executable.rsplit(".", 1)[0]
        allowed = {"pytest", "python", "py", "npm", "node", "tsc", "ruff", "mypy", "git", "pip"}
        backend_python = False
        if executable == "python" and os.path.dirname(normalized[0]):
            with suppress(OSError):
                backend_python = Path(normalized[0]).resolve() == Path(sys.executable).resolve()
        if executable not in allowed or (os.path.dirname(normalized[0]) and executable == "python" and not backend_python):
            raise AgentCommandError("This command is not allowlisted for Agent Mode", code="command_not_allowed")
        if executable == "npm":
            if len(normalized) < 2 or normalized[1] not in {"test", "run"} or (normalized[1] == "run" and len(normalized) < 3) or any(item.startswith("-") and item not in {"--", "--if-present"} for item in normalized[2:]):
                raise AgentCommandError("Only npm test and npm run <build|lint|test|typecheck> are allowed", code="command_not_allowed")
            if normalized[1] == "run" and normalized[2] not in {"build", "lint", "test", "typecheck"}:
                raise AgentCommandError("Only approved npm project scripts are allowed", code="command_not_allowed")
        elif executable == "python":
            if len(normalized) >= 3 and normalized[1] == "-m" and normalized[2] not in {"pytest", "compileall", "pip", "unittest"}:
                raise AgentCommandError("Python module execution is limited to approved development checks", code="command_not_allowed")
            if len(normalized) >= 3 and normalized[1] == "-m" and normalized[2] == "unittest" and (len(normalized) < 4 or normalized[3] != "discover"):
                raise AgentCommandError("Only python -m unittest discover is allowed", code="command_not_allowed")
            if len(normalized) >= 2 and normalized[1] in {"-c", "-mypy"}:
                raise AgentCommandError("Inline Python execution is not allowed", code="command_not_allowed")
            if len(normalized) >= 3 and normalized[1] == "-m" and normalized[2] == "pip" and normalized[3:] != ["check"]:
                raise AgentCommandError("Only python -m pip check is allowed", code="command_not_allowed")
            if len(normalized) >= 3 and normalized[1] == "-m" and normalized[2] == "compileall" and any(item in {"-i", "-e"} for item in normalized[3:]):
                raise AgentCommandError("Compile checks cannot change import paths", code="command_not_allowed")
        elif executable == "py" and len(normalized) >= 2 and normalized[1] in {"-c", "-m"} and (len(normalized) < 3 or normalized[2] != "pytest"):
            raise AgentCommandError("The py launcher is limited to pytest or workspace files", code="command_not_allowed")
        elif executable in {"node", "py"}:
            if len(normalized) < 2 or normalized[1].startswith("-"):
                raise AgentCommandError("Only workspace source files may be executed", code="command_not_allowed")
        elif executable == "git":
            if len(normalized) < 2 or normalized[1] not in {"status", "diff"} or any(item in {"-C", "--git-dir", "--work-tree", "--config", "-c"} for item in normalized[2:]):
                raise AgentCommandError("Only workspace git status and git diff are allowed", code="command_not_allowed")
        elif executable == "pip":
            if normalized[1:] != ["check"]:
                raise AgentCommandError("Only pip check is allowed; package installation is blocked", code="command_not_allowed")
        elif executable in {"tsc", "ruff", "mypy"} and any(item in {"-c", "--config", "--config-file"} for item in normalized[1:]):
            raise AgentCommandError("Configurable command execution is disabled", code="command_not_allowed")
        root = self.workspace_service.root_for(workspace_id)
        for item in normalized[1:]:
            if item.startswith("-") or item in {"test", "build", "lint", "run", "pytest", "unittest", "discover"}:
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
        return AgentCommand(command=normalized, cwd=str(root), timeout_seconds=timeout_seconds, approval_key=approval_key)

    @staticmethod
    def _safe_environment() -> dict[str, str]:
        allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "MANTIS_OFFLINE_MODE", "MANTIS_WORKER_PROVIDER", "PYTHONUNBUFFERED", "PYTHONIOENCODING", "CI"}
        return {key: value for key, value in os.environ.items() if key.upper() in allowed}

    async def run(self, workspace_id: str, command: AgentCommand, *, request_id: str | None = None, cancel_event: asyncio.Event | None = None) -> AgentCommandResult:
        root = self.workspace_service.root_for(workspace_id)
        if str(root) != command.cwd:
            raise AgentCommandError("Command working directory no longer matches the workspace", code="workspace_mismatch")
        request_id = request_id or command.approval_key
        cancel_event = cancel_event or asyncio.Event()
        executable = shutil.which(command.command[0]) or shutil.which(f"{command.command[0]}.cmd")
        if not executable:
            raise AgentCommandError("The requested command is not installed", code="command_unavailable")
        env = self._safe_environment()
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        process = await asyncio.create_subprocess_exec(executable, *command.command[1:], cwd=root, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env, creationflags=creationflags)
        self._running[request_id] = process
        self._cancel_events[request_id] = cancel_event
        started = perf_counter()
        try:
            communication = asyncio.create_task(process.communicate())
            cancel_wait = asyncio.create_task(cancel_event.wait())
            try:
                done, _ = await asyncio.wait({communication, cancel_wait}, timeout=command.timeout_seconds, return_when=asyncio.FIRST_COMPLETED)
                if cancel_wait in done and cancel_event.is_set():
                    await self._terminate(process)
                    with suppress(asyncio.CancelledError):
                        await communication
                    return AgentCommandResult(command=command.command, exit_code=None, stdout="", stderr="Command cancelled", duration_ms=(perf_counter() - started) * 1000, cancelled=True)
                if communication not in done:
                    await self._terminate(process)
                    communication.cancel()
                    with suppress(asyncio.CancelledError):
                        await communication
                    return AgentCommandResult(command=command.command, exit_code=None, stdout="", stderr="Approved command timed out", duration_ms=(perf_counter() - started) * 1000, timed_out=True)
                stdout, stderr = communication.result()
            except asyncio.CancelledError:
                await self._terminate(process)
                communication.cancel()
                with suppress(asyncio.CancelledError):
                    await communication
                raise
            finally:
                cancel_wait.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_wait
        finally:
            self._running.pop(request_id, None)
            self._cancel_events.pop(request_id, None)
        output_limit = self.max_output_chars
        decoded_stdout = stdout.decode("utf-8", errors="replace")
        decoded_stderr = stderr.decode("utf-8", errors="replace")
        truncated = len(decoded_stdout) > output_limit or len(decoded_stderr) > output_limit
        return AgentCommandResult(command=command.command, exit_code=process.returncode, stdout=decoded_stdout[:output_limit], stderr=decoded_stderr[:output_limit], duration_ms=(perf_counter() - started) * 1000, truncated=truncated)

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        if os.name == "nt":
            taskkill = shutil.which("taskkill")
            if taskkill:
                subprocess.run([taskkill, "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
            else:
                process.kill()
        else:
            process.kill()
        with suppress(Exception):
            await asyncio.wait_for(process.wait(), timeout=5)

    async def cancel(self, request_id: str) -> bool:
        event = self._cancel_events.get(request_id)
        if event is None:
            return False
        event.set()
        return True
