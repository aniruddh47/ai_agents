"""Bounded, user-initiated execution for the Mantis editor."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from backend.services.workspace_service import WorkspaceError, WorkspaceService


class CodeRunnerError(WorkspaceError):
    code = "code_runner_error"


class CodeRunner:
    timeout_seconds = 10.0
    max_output_chars = 20_000
    supported_suffixes = {
        ".py", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx",
        ".java", ".go", ".rb", ".php", ".ps1", ".sh", ".bash",
    }

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    async def run(self, workspace_id: str, relative_path: str, content: str) -> dict[str, object]:
        path = self.workspace_service.safe_path(workspace_id, relative_path, must_exist=True)
        if not path.is_file():
            raise CodeRunnerError("Only files can be executed", code="not_a_file")
        if path.suffix.lower() not in self.supported_suffixes:
            raise CodeRunnerError("This file type is not directly executable. Use the integrated terminal or configure a task.", code="unsupported_language")
        if len(content.encode("utf-8")) > self.workspace_service.max_read_bytes:
            raise CodeRunnerError("File exceeds the Mantis execution size limit", code="file_too_large")

        source_dir = Path(tempfile.mkdtemp(prefix="mantis-run-"))
        source_path = source_dir / path.name
        source_path.write_text(content, encoding="utf-8", newline="")
        suffix = path.suffix.lower()
        if suffix == ".py":
            runtime, command, language = sys.executable, [sys.executable, "-u", str(source_path)], "python"
        elif suffix in {".js", ".mjs", ".cjs"}:
            runtime = shutil.which("node")
            command, language = ([runtime, str(source_path)] if runtime else None), "javascript"
        elif suffix in {".ts", ".mts", ".cts", ".tsx", ".jsx"}:
            runtime = shutil.which("npx")
            command, language = ([runtime, "--no-install", "tsx", str(source_path)] if runtime else None), "typescript"
        elif suffix == ".java":
            runtime = shutil.which("java")
            command, language = ([runtime, str(source_path)] if runtime else None), "java"
        elif suffix == ".go":
            runtime = shutil.which("go")
            command, language = ([runtime, "run", str(source_path)] if runtime else None), "go"
        elif suffix == ".rb":
            runtime = shutil.which("ruby")
            command, language = ([runtime, str(source_path)] if runtime else None), "ruby"
        elif suffix == ".php":
            runtime = shutil.which("php")
            command, language = ([runtime, str(source_path)] if runtime else None), "php"
        elif suffix == ".ps1":
            runtime = shutil.which("pwsh") or shutil.which("powershell") or shutil.which("powershell.exe")
            command, language = ([runtime, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(source_path)] if runtime else None), "powershell"
        else:
            runtime = shutil.which("bash") or shutil.which("sh")
            command, language = ([runtime, str(source_path)] if runtime else None), "shell"
        if not command:
            shutil.rmtree(source_dir, ignore_errors=True)
            raise CodeRunnerError(f"The runtime for {language} is not installed or is not available on PATH", code="runtime_unavailable")

        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in {"GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
        }
        started = perf_counter()
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=self.workspace_service.root_for(workspace_id),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=environment,
            )
        except (OSError, ValueError) as exc:
            shutil.rmtree(source_dir, ignore_errors=True)
            raise CodeRunnerError("The selected runtime could not be started", code="runtime_error") from exc
        try:
            output, _ = await asyncio.wait_for(
                process.communicate(),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            process.kill()
            await process.communicate()
            shutil.rmtree(source_dir, ignore_errors=True)
            return {
                "status": "timeout",
                "language": language,
                "exit_code": None,
                "output": f"Execution stopped after {self.timeout_seconds:.0f} seconds.",
                "duration_ms": round((perf_counter() - started) * 1000, 1),
            }
        except OSError as exc:
            shutil.rmtree(source_dir, ignore_errors=True)
            raise CodeRunnerError("The selected runtime could not be started", code="runtime_error") from exc

        shutil.rmtree(source_dir, ignore_errors=True)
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
