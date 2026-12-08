"""Interactive, user-owned terminal sessions for Mantis."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from backend.services.workspace_service import WorkspaceService


class TerminalService:
    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    async def serve(self, websocket: WebSocket, workspace_id: str) -> None:
        root = self.workspace_service.root_for(workspace_id)
        await websocket.accept()
        process = await self._start_process(root)
        reader = asyncio.create_task(self._forward_output(websocket, process))
        try:
            while True:
                raw = await websocket.receive_text()
                message: Any = json.loads(raw)
                if not isinstance(message, dict):
                    continue
                if message.get("type") == "input":
                    data = str(message.get("data", ""))
                    if process.stdin and data:
                        process.stdin.write(data.encode("utf-8"))
                        await process.stdin.drain()
                elif message.get("type") == "interrupt" and process.stdin:
                    process.stdin.write(b"\x03")
                    await process.stdin.drain()
                elif message.get("type") == "close":
                    break
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            reader.cancel()
            try:
                await reader
            except asyncio.CancelledError:
                pass
            await self._stop_process(process)

    async def _start_process(self, root: Path) -> asyncio.subprocess.Process:
        if sys.platform == "win32":
            shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
            escaped_root = str(root).replace("'", "''")
            command = [
                shell,
                "-NoLogo",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-NoExit",
                "-Command",
                f"$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new(); Set-Location -LiteralPath '{escaped_root}'",
            ]
        else:
            shell = shutil.which("bash") or "/bin/sh"
            command = [shell, "-i"]
        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in {"GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
        }
        return await asyncio.create_subprocess_exec(
            *command,
            cwd=str(root),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=environment,
        )

    async def _forward_output(self, websocket: WebSocket, process: asyncio.subprocess.Process) -> None:
        if not process.stdout:
            return
        while True:
            data = await process.stdout.read(4096)
            if not data:
                break
            try:
                await websocket.send_text(json.dumps({"type": "output", "data": data.decode("utf-8", errors="replace")}))
            except (WebSocketDisconnect, RuntimeError):
                break

    @staticmethod
    async def _stop_process(process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=2)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        if process.stdin:
            process.stdin.close()
        transport = getattr(process, "_transport", None)
        if transport is not None:
            transport.close()
