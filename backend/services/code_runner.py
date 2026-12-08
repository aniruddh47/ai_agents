"""Bounded, user-initiated execution for the Mantis editor."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path
from time import perf_counter

from backend.services.workspace_service import WorkspaceError, WorkspaceService


class CodeRunnerError(WorkspaceError):
    code = "code_runner_error"


class CodeRunner:
    timeout_seconds = 10.0
    max_output_chars = 20_000
    supported_suffixes = {".py", ".js", ".mjs", ".cjs"}

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    async def run(self, workspace_id: str, relative_path: str, content: str) -> dict[str, object]:
        path = self.workspace_service.safe_path(workspace_id, relative_path, must_exist=True)
        if not path.is_file():
            raise CodeRunnerError("Only files can be executed", code="not_a_file")
        if path.suffix.lower() not in self.supported_suffixes:
            raise CodeRunnerError("Mantis currently runs Python and JavaScript files only", code="unsupported_language")
        if len(content.encode("utf-8")) > self.workspace_service.max_read_bytes:
            raise CodeRunnerError("File exceeds the Mantis execution size limit", code="file_too_large")

        if path.suffix.lower() == ".py":
            command = [sys.executable, "-"]
            language = "python"
        else:
            node = shutil.which("node")
            if not node:
                raise CodeRunnerError("Node.js is not installed or is not available on PATH", code="runtime_unavailable")
            command = [node, "-"]
            language = "javascript"

        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in {"GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
        }
        started = perf_counter()
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=self.workspace_service.root_for(workspace_id),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=environment,
        )
        try:
            output, _ = await asyncio.wait_for(
                process.communicate(content.encode("utf-8")),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            process.kill()
            await process.communicate()
            return {
                "status": "timeout",
                "language": language,
                "exit_code": None,
                "output": f"Execution stopped after {self.timeout_seconds:.0f} seconds.",
                "duration_ms": round((perf_counter() - started) * 1000, 1),
            }
        except OSError as exc:
            raise CodeRunnerError("The selected runtime could not be started", code="runtime_error") from exc

        text = output.decode("utf-8", errors="replace")
        if len(text) > self.max_output_chars:
            text = text[: self.max_output_chars] + "\n\n[output truncated]"
        return {
            "status": "success" if process.returncode == 0 else "error",
            "language": language,
            "exit_code": process.returncode,
            "output": text or "Process finished without output.",
            "duration_ms": round((perf_counter() - started) * 1000, 1),
        }
