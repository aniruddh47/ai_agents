"""Explicit-approval command policy for Mantis Agent Mode."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import shutil
import subprocess
from time import perf_counter

from backend.agents.development.schemas import AgentCommand, AgentCommandResult
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class AgentCommandError(WorkspaceError):
    code = "agent_command_rejected"


class AgentCommandService:
    max_output_chars = 20_000

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    def validate(self, workspace_id: str, command: list[str], timeout_seconds: float = 30) -> AgentCommand:
        if not isinstance(timeout_seconds, (int, float)) or not math.isfinite(float(timeout_seconds)) or not 1 <= float(timeout_seconds) <= 120:
            raise AgentCommandError("Command timeout must be between 1 and 120 seconds", code="invalid_command")
        if not isinstance(command, list) or not command or len(command) > 20 or any(not isinstance(item, str) or not item or "\x00" in item for item in command):
            raise AgentCommandError("Command must be a non-empty argument array", code="invalid_command")
        normalized = [item.strip() for item in command]
        executable = os.path.basename(normalized[0]).lower()
        if executable.endswith(".cmd"):
            executable = executable[:-4]
        allowed = {"pytest", "python", "py", "npm", "node", "tsc", "ruff", "mypy"}
        if executable not in allowed:
            raise AgentCommandError("This command is not allowlisted for Agent Mode", code="command_not_allowed")
        if executable == "npm":
            if len(normalized) < 2 or normalized[1] not in {"test", "run"} or (normalized[1] == "run" and len(normalized) < 3) or any(item.startswith("-") and item not in {"--", "--if-present"} for item in normalized[2:]):
                raise AgentCommandError("Only npm test and npm run <build|lint|test> are allowed", code="command_not_allowed")
            if normalized[1] == "run" and normalized[2] not in {"build", "lint", "test"}:
                raise AgentCommandError("Only npm build, lint, and test scripts are allowed", code="command_not_allowed")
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
        return AgentCommand(command=normalized, cwd=str(root), timeout_seconds=timeout_seconds, approval_key=approval_key)

    async def run(self, workspace_id: str, command: AgentCommand) -> AgentCommandResult:
        root = self.workspace_service.root_for(workspace_id)
        if str(root) != command.cwd:
            raise AgentCommandError("Command working directory no longer matches the workspace", code="workspace_mismatch")
        executable = shutil.which(command.command[0]) or shutil.which(f"{command.command[0]}.cmd")
        if not executable:
            raise AgentCommandError("The requested command is not installed", code="command_unavailable")
        secret_suffixes = ("_API_KEY", "_KEY", "_TOKEN", "_PASSWORD", "_SECRET", "_PRIVATE_KEY")
        env = {key: value for key, value in os.environ.items() if not key.upper().endswith(secret_suffixes)}
        process = await asyncio.create_subprocess_exec(executable, *command.command[1:], cwd=root, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
        started = perf_counter()
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=command.timeout_seconds)
        except asyncio.TimeoutError as exc:
            if os.name == "nt":
                taskkill = shutil.which("taskkill")
                if taskkill:
                    subprocess.run([taskkill, "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
            else:
                process.kill()
            await process.communicate()
            raise AgentCommandError("Approved command timed out", code="command_timeout") from exc
        output_limit = self.max_output_chars
        decoded_stdout = stdout.decode("utf-8", errors="replace")
        decoded_stderr = stderr.decode("utf-8", errors="replace")
        truncated = len(decoded_stdout) > output_limit or len(decoded_stderr) > output_limit
        return AgentCommandResult(command=command.command, exit_code=process.returncode, stdout=decoded_stdout[:output_limit], stderr=decoded_stderr[:output_limit], duration_ms=(perf_counter() - started) * 1000, truncated=truncated)
