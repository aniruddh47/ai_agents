"""Workspace-scoped Debug Adapter Protocol bridge for debugpy."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import sys
import subprocess
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from backend.services.lsp_service import encode_json_rpc, read_json_rpc
from backend.services.workspace_service import WorkspaceError, WorkspaceService
from backend.services.process_environment import sanitized_process_environment

logger = logging.getLogger(__name__)
MAX_DAP_MESSAGE_BYTES = 1_000_000
ALLOWED_DAP_REQUESTS = {
    "initialize", "launch", "configurationDone", "setBreakpoints", "setExceptionBreakpoints",
    "threads", "stackTrace", "scopes", "variables", "continue", "next", "stepIn", "stepOut",
    "pause", "evaluate", "disconnect", "terminate", "loadedSources", "modules", "source",
}


class DebuggerService:
    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    @staticmethod
    def status() -> dict[str, Any]:
        available = importlib.util.find_spec("debugpy") is not None
        return {"available": available, "adapter": "debugpy (DAP)",
                "install": None if available else f'Install the optional debugger adapter: "{sys.executable}" -m pip install debugpy'}

    async def bridge(self, websocket: WebSocket, workspace_id: str) -> None:
        root = self.workspace_service.root_for(workspace_id)
        await websocket.accept(subprotocol=websocket.scope.get("mantis.auth_subprotocol"))
        if importlib.util.find_spec("debugpy") is None:
            await websocket.send_json({"type": "mantis_debugger_error", "message": "debugpy is not installed. Install it in the Mantis Python environment to enable DAP debugging."})
            await websocket.close(code=1011, reason="debugpy unavailable")
            return
        environment = sanitized_process_environment()
        try:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "debugpy.adapter", cwd=str(root), env=environment,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                **({"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)} if os.name == "nt" else {"start_new_session": True}),
            )
        except (OSError, ValueError) as exc:
            await websocket.send_json({"type": "mantis_debugger_error", "message": f"Could not start debugpy adapter ({type(exc).__name__})."})
            await websocket.close(code=1011, reason="debugpy failed to start")
            return
        reader = asyncio.create_task(self._forward(process.stdout, websocket, workspace_id))
        stderr = asyncio.create_task(self._drain_stderr(process.stderr))
        try:
            while True:
                raw = await websocket.receive_text()
                if len(raw.encode("utf-8")) > MAX_DAP_MESSAGE_BYTES:
                    await websocket.send_json({"type": "mantis_debugger_error", "message": "DAP message is too large."})
                    continue
                try:
                    message = json.loads(raw)
                    self._validate_request(root, workspace_id, message)
                    frame = encode_json_rpc(message)
                except (json.JSONDecodeError, ValueError, WorkspaceError) as exc:
                    await websocket.send_json({"type": "mantis_debugger_error", "message": str(exc)[:300]})
                    continue
                if process.stdin is None:
                    break
                process.stdin.write(frame)
                await process.stdin.drain()
                if message.get("command") in {"disconnect", "terminate"}:
                    break
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            reader.cancel(); stderr.cancel()
            await asyncio.gather(reader, stderr, return_exceptions=True)
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 2)
                except asyncio.TimeoutError:
                    process.kill(); await process.wait()

    def _validate_request(self, root: Path, workspace_id: str, message: Any) -> None:
        if not isinstance(message, dict) or message.get("type") != "request":
            raise ValueError("Only Debug Adapter Protocol requests are accepted from the editor.")
        command = message.get("command")
        if command not in ALLOWED_DAP_REQUESTS:
            raise ValueError(f"DAP request is not allowed: {str(command)[:80]}")
        arguments = message.get("arguments") or {}
        if command == "launch":
            program = arguments.get("program") if isinstance(arguments, dict) else None
            if not isinstance(program, str) or not program:
                raise ValueError("Choose a Python file inside the active workspace to debug.")
            candidate = Path(program)
            if not candidate.is_absolute():
                candidate = root / candidate
            try:
                relative = candidate.resolve(strict=False).relative_to(root).as_posix()
            except ValueError as exc:
                raise ValueError("The debug target is outside this workspace.") from exc
            safe = self.workspace_service.safe_path(workspace_id, relative, must_exist=True)
            if safe.suffix.casefold() != ".py" or not safe.is_file():
                raise ValueError("debugpy can launch Python files from this workspace only.")
            arguments["program"] = str(safe)
            arguments["cwd"] = str(root)
            arguments["console"] = "internalConsole"
            arguments.pop("env", None)
            arguments.pop("python", None)
        if command == "setBreakpoints":
            source = arguments.get("source", {}) if isinstance(arguments, dict) else {}
            path = source.get("path") if isinstance(source, dict) else None
            if not isinstance(path, str) or not path:
                raise ValueError("Breakpoint source path is required.")
            candidate = Path(path)
            try:
                relative = candidate.resolve(strict=False).relative_to(root).as_posix()
            except ValueError as exc:
                raise ValueError("Breakpoint path is outside this workspace.") from exc
            safe = self.workspace_service.safe_path(workspace_id, relative, must_exist=True)
            source["path"] = str(safe)

    async def _forward(self, stdout: asyncio.StreamReader | None, websocket: WebSocket, workspace_id: str) -> None:
        if stdout is None:
            return
        while True:
            message = await read_json_rpc(stdout)
            if message is None:
                return
            await websocket.send_json(message)

    @staticmethod
    async def _drain_stderr(stderr: asyncio.StreamReader | None) -> None:
        if stderr is None:
            return
        while line := await stderr.readline():
            logger.warning("debugpy adapter: %s", line.decode("utf-8", errors="replace")[:1_000].rstrip())
