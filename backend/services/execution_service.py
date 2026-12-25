"""Streaming, workspace-scoped execution for user-approved run actions."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from backend.services.workspace_service import WorkspaceError, WorkspaceService
from backend.services.task_service import TaskService


class ExecutionError(WorkspaceError):
    code = "execution_error"


@dataclass
class ExecutionSession:
    process: asyncio.subprocess.Process
    source_dir: Path | None
    started: float
    language: str
    session_id: str

    async def write_input(self, value: str) -> None:
        if self.process.stdin is None or self.process.returncode is not None:
            return
        self.process.stdin.write(value.encode("utf-8"))
        await self.process.stdin.drain()

    async def stop(self) -> None:
        if self.process.returncode is None:
            if os.name == "nt":
                await asyncio.to_thread(
                    subprocess.run,
                    ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.source_dir is not None:
            shutil.rmtree(self.source_dir, ignore_errors=True)


class ExecutionService:
    # Interactive programs may pause at input() while the user is typing.
    # The Stop control remains available for long-running programs.
    timeout_seconds = 120.0
    max_output_chars = 20_000
    supported_suffixes = {
        ".py", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx",
        ".java", ".go", ".rb", ".php", ".ps1", ".sh", ".bash",
    }

    def __init__(self, workspace_service: WorkspaceService, task_service: TaskService | None = None):
        self.workspace_service = workspace_service
        self.task_service = task_service or TaskService(workspace_service)

    def _command(self, path: Path, source_path: Path) -> tuple[list[str], str]:
        suffix = path.suffix.lower()
        if suffix == ".py":
            return [sys.executable, "-u", str(source_path)], "python"
        if suffix in {".js", ".mjs", ".cjs"}:
            runtime = shutil.which("node")
            command = [runtime, str(source_path)] if runtime else None
            language = "javascript"
        elif suffix in {".ts", ".mts", ".cts", ".tsx", ".jsx"}:
            runtime = shutil.which("npx")
            command = [runtime, "--no-install", "tsx", str(source_path)] if runtime else None
            language = "typescript"
        elif suffix == ".java":
            runtime = shutil.which("java")
            command = [runtime, str(source_path)] if runtime else None
            language = "java"
        elif suffix == ".go":
            runtime = shutil.which("go")
            command = [runtime, "run", str(source_path)] if runtime else None
            language = "go"
        elif suffix == ".rb":
            runtime = shutil.which("ruby")
            command = [runtime, str(source_path)] if runtime else None
            language = "ruby"
        elif suffix == ".php":
            runtime = shutil.which("php")
            command = [runtime, str(source_path)] if runtime else None
            language = "php"
        elif suffix == ".ps1":
            runtime = shutil.which("pwsh") or shutil.which("powershell") or shutil.which("powershell.exe")
            command = [runtime, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(source_path)] if runtime else None
            language = "powershell"
        else:
            runtime = shutil.which("bash") or shutil.which("sh")
            command = [runtime, str(source_path)] if runtime else None
            language = "shell"
        if not command:
            raise ExecutionError(f"The runtime for {language} is not installed or is not available on PATH", code="runtime_unavailable")
        return command, language

    async def start(self, workspace_id: str, relative_path: str, content: str) -> ExecutionSession:
        path = self.workspace_service.safe_path(workspace_id, relative_path, must_exist=True)
        if not path.is_file():
            raise ExecutionError("Only files can be executed", code="not_a_file")
        if path.suffix.lower() not in self.supported_suffixes:
            raise ExecutionError("This file type is not directly executable. Use the integrated terminal or configure a task.", code="unsupported_language")
        if len(content.encode("utf-8")) > self.workspace_service.max_read_bytes:
            raise ExecutionError("File exceeds the Mantis execution size limit", code="file_too_large")

        source_dir = Path(tempfile.mkdtemp(prefix="mantis-run-"))
        source_path = source_dir / path.name
        source_path.write_text(content, encoding="utf-8", newline="")
        command, language = self._command(path, source_path)
        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in {"GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
        }
        kwargs: dict[str, Any] = {
            "cwd": str(self.workspace_service.root_for(workspace_id)),
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": environment,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            process = await asyncio.create_subprocess_exec(*command, **kwargs)
        except (OSError, ValueError) as exc:
            shutil.rmtree(source_dir, ignore_errors=True)
            raise ExecutionError("The selected runtime could not be started", code="runtime_error") from exc
        return ExecutionSession(process, source_dir, perf_counter(), language, uuid.uuid4().hex)

    async def start_command(self, workspace_id: str, command: list[str]) -> ExecutionSession:
        if not command:
            raise ExecutionError("Task command cannot be empty", code="invalid_task")
        executable = Path(command[0]).name.lower()
        if executable in {"python", "python3", "py", "python.exe", "py.exe"}:
            resolved = [sys.executable, *command[1:]]
        elif executable in {"pytest", "pytest.exe"}:
            resolved = [sys.executable, "-m", "pytest", *command[1:]]
        elif executable in TaskService.allowed_commands:
            located = shutil.which(command[0])
            if not located:
                raise ExecutionError(f"{command[0]} is not installed or is not available on PATH", code="runtime_unavailable")
            resolved = [located, *command[1:]]
        else:
            raise ExecutionError("Task executable is not approved", code="task_command_not_allowed")
        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in {"GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
        }
        kwargs: dict[str, Any] = {"cwd": str(self.workspace_service.root_for(workspace_id)), "stdin": asyncio.subprocess.PIPE, "stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE, "env": environment}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            process = await asyncio.create_subprocess_exec(*resolved, **kwargs)
        except (OSError, ValueError) as exc:
            raise ExecutionError("The configured task could not be started", code="runtime_error") from exc
        return ExecutionSession(process, None, perf_counter(), "task", uuid.uuid4().hex)

    async def stream(self, websocket: WebSocket, workspace_id: str) -> None:
        await websocket.accept(subprotocol=websocket.scope.get("mantis.auth_subprotocol"))
        session: ExecutionSession | None = None
        try:
            raw = await websocket.receive_text()
            try:
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    raise ValueError("run request must be an object")
                if isinstance(payload.get("task"), str):
                    task = next((item for item in self.task_service.list(workspace_id) if item["label"] == payload["task"]), None)
                    if task is None:
                        raise ExecutionError("Configured task was not found", code="task_not_found")
                    session = await self.start_command(workspace_id, list(task["command"]))
                else:
                    session = await self.start(workspace_id, str(payload.get("path", "")), str(payload.get("content", "")))
            except (json.JSONDecodeError, ValueError, ExecutionError) as exc:
                await websocket.send_json({"type": "error", "code": getattr(exc, "code", "invalid_request"), "message": str(exc)})
                return

            await websocket.send_json({"type": "started", "session_id": session.session_id, "language": session.language})
            queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            readers = [
                asyncio.create_task(self._read_stream(session.process.stdout, "stdout", queue)),
                asyncio.create_task(self._read_stream(session.process.stderr, "stderr", queue)),
            ]
            control = asyncio.create_task(websocket.receive_text())
            timeout = asyncio.create_task(asyncio.sleep(self.timeout_seconds))
            wait_task = asyncio.create_task(session.process.wait())
            stopped = False
            output_size = 0
            stream_done = 0
            while True:
                queue_item = asyncio.create_task(queue.get())
                done, pending = await asyncio.wait({queue_item, control, timeout, wait_task}, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    if task is not control and task is not timeout and task is not wait_task:
                        task.cancel()
                if queue_item in done:
                    event = queue_item.result()
                    if event["type"] == "stream_done":
                        stream_done += 1
                    else:
                        data = event["data"]
                        remaining = max(0, self.max_output_chars - output_size)
                        if remaining:
                            clipped = data[:remaining]
                            output_size += len(clipped)
                            await websocket.send_json({"type": "output", "channel": event["channel"], "data": clipped})
                    if stream_done < 2:
                        continue
                if timeout in done and session.process.returncode is None:
                    await websocket.send_json({"type": "timeout", "duration_ms": round((perf_counter() - session.started) * 1000, 1)})
                    stopped = True
                    await session.stop()
                    # The process is gone, but its pipes can still contain
                    # output written before the timeout. Continue until both
                    # readers reach EOF.
                if control in done:
                    try:
                        message = json.loads(control.result())
                        if not isinstance(message, dict):
                            raise ValueError("execution message must be an object")
                        if message.get("type") == "input":
                            await session.write_input(str(message.get("data", "")))
                        elif message.get("type") == "stop":
                            stopped = True
                            await websocket.send_json({"type": "stopping"})
                            await session.stop()
                            # Let the stream readers drain output produced
                            # before the process was interrupted.
                    except (json.JSONDecodeError, ValueError) as exc:
                        await websocket.send_json({"type": "error", "code": "invalid_message", "message": str(exc)})
                    except WebSocketDisconnect:
                        stopped = True
                        break
                    control = asyncio.create_task(websocket.receive_text())
                # Process.wait() can finish before either pipe reader has
                # delivered its final buffered bytes. Keep draining both
                # streams before sending the exit event or cancelling readers.
                if stream_done >= 2 and (wait_task in done or session.process.returncode is not None):
                    break

            if session.process.returncode is None and stopped:
                await session.stop()
            status = "stopped" if stopped else "success" if session.process.returncode == 0 else "error"
            await websocket.send_json({"type": "exit", "status": status, "exit_code": session.process.returncode, "duration_ms": round((perf_counter() - session.started) * 1000, 1)})
            for task in (*readers, control, timeout, wait_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(*readers, control, timeout, wait_task, return_exceptions=True)
        except WebSocketDisconnect:
            if session is not None:
                await session.stop()
        finally:
            if session is not None:
                await session.stop()

    @staticmethod
    async def _read_stream(reader: asyncio.StreamReader | None, channel: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        if reader is None:
            await queue.put({"type": "stream_done", "channel": channel})
            return
        while True:
            data = await reader.read(4096)
            if not data:
                break
            await queue.put({"type": "output", "channel": channel, "data": data.decode("utf-8", errors="replace")})
        await queue.put({"type": "stream_done", "channel": channel})
