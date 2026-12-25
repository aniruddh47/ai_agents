"""PTY-backed, user-owned terminal sessions for Mantis."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import threading
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from backend.services.workspace_service import WorkspaceService

logger = logging.getLogger(__name__)


class _WindowsPtySession:
    def __init__(self, process: Any):
        self.process = process
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._stop_event = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                data = self.process.read(4096)
            except (EOFError, OSError, RuntimeError):
                data = ""
            if not data:
                break
            try:
                self._loop.call_soon_threadsafe(self._queue.put_nowait, data)
            except RuntimeError:
                return
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, None)
        except RuntimeError:
            pass

    async def read(self, size: int = 4096) -> str:
        try:
            data = await self._queue.get()
        except (asyncio.CancelledError, RuntimeError):
            return ""
        return data or ""

    async def write(self, data: str) -> None:
        await asyncio.to_thread(self.process.write, data)

    async def resize(self, cols: int, rows: int) -> None:
        await asyncio.to_thread(self.process.setwinsize, rows, cols)

    async def stop(self) -> None:
        self._stop_event.set()
        if self.process.isalive():
            await asyncio.to_thread(self.process.terminate)
        try:
            await asyncio.wait_for(asyncio.to_thread(self.process.close), timeout=2)
        except (asyncio.TimeoutError, OSError, RuntimeError):
            pass


class _UnixPtySession:
    def __init__(self, process: asyncio.subprocess.Process, master_fd: int):
        self.process = process
        self.master_fd = master_fd

    async def read(self, size: int = 4096) -> str:
        while True:
            try:
                data = os.read(self.master_fd, size)
                return data.decode("utf-8", errors="replace") if data else ""
            except BlockingIOError:
                await asyncio.sleep(0.01)
            except (OSError, ValueError):
                return ""

    async def write(self, data: str) -> None:
        await asyncio.to_thread(os.write, self.master_fd, data.encode("utf-8"))

    async def resize(self, cols: int, rows: int) -> None:
        import fcntl
        import struct
        import termios

        await asyncio.to_thread(
            fcntl.ioctl,
            self.master_fd,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, cols, 0, 0),
        )

    async def stop(self) -> None:
        if self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
        try:
            os.close(self.master_fd)
        except OSError:
            pass


class TerminalService:
    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    async def serve(self, websocket: WebSocket, workspace_id: str, shell: str = "powershell") -> None:
        root = self.workspace_service.root_for(workspace_id)
        await websocket.accept(subprotocol=websocket.scope.get("mantis.auth_subprotocol"))
        try:
            session = await self._start_process(root, shell)
        except Exception as exc:
            logger.exception("Failed to start PTY shell for workspace %s", workspace_id)
            try:
                await websocket.send_text(json.dumps({"type": "error", "data": f"Terminal failed to start: {exc}"}))
            except (WebSocketDisconnect, RuntimeError):
                pass
            return

        reader = asyncio.create_task(self._forward_output(websocket, session))
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    message: Any = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("Received malformed terminal message for workspace %s", workspace_id)
                    await websocket.send_text(json.dumps({"type": "error", "data": "Malformed terminal message."}))
                    continue
                if not isinstance(message, dict):
                    await websocket.send_text(json.dumps({"type": "error", "data": "Terminal message must be an object."}))
                    continue
                message_type = message.get("type")
                if message_type == "input":
                    data = str(message.get("data", ""))
                    if data:
                        await session.write(data)
                elif message_type == "interrupt":
                    await session.write("\x03")
                elif message_type == "resize":
                    try:
                        cols = max(1, min(int(message.get("cols", 120)), 500))
                        rows = max(1, min(int(message.get("rows", 30)), 200))
                        await session.resize(cols, rows)
                    except (TypeError, ValueError, OSError, RuntimeError) as exc:
                        await websocket.send_text(json.dumps({"type": "error", "data": f"Invalid terminal size: {exc}"}))
                elif message_type == "close":
                    break
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            reader.cancel()
            try:
                await reader
            except asyncio.CancelledError:
                pass
            await session.stop()

    async def _start_process(self, root: Path, shell_choice: str = "powershell") -> _WindowsPtySession | _UnixPtySession:
        # Do not pass provider credentials into user-owned terminal sessions.
        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in {"GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
        }
        shell_choice = shell_choice.lower().replace(" ", "-")
        if sys.platform == "win32":
            try:
                from winpty import PtyProcess
            except ImportError as exc:
                raise RuntimeError("Windows PTY support is unavailable; install pywinpty.") from exc
            if shell_choice in {"powershell", "pwsh"}:
                shell = "pwsh" if shutil.which("pwsh") else "powershell.exe"
                command = f"{shell} -NoLogo -NoProfile -ExecutionPolicy Bypass"
            elif shell_choice == "cmd":
                command = "cmd.exe /Q"
            elif shell_choice in {"git-bash", "bash"}:
                shell = shutil.which("bash")
                if not shell:
                    raise RuntimeError("Git Bash is not installed or is not available on PATH.")
                command = f'"{shell}" --login -i'
            elif shell_choice == "wsl":
                if not shutil.which("wsl.exe"):
                    raise RuntimeError("WSL is not installed or is not available on PATH.")
                command = "wsl.exe"
            else:
                raise RuntimeError(f"Unsupported terminal shell: {shell_choice}")
            process = await asyncio.to_thread(
                PtyProcess.spawn,
                command,
                dimensions=(30, 120),
                env=environment,
                cwd=str(root),
            )
            return _WindowsPtySession(process)

        import pty

        if shell_choice in {"bash", "powershell", "pwsh"}:
            shell = shutil.which("bash") or "/bin/sh"
        elif shell_choice == "zsh":
            shell = shutil.which("zsh")
            if not shell:
                raise RuntimeError("zsh is not installed or is not available on PATH.")
        elif shell_choice == "sh":
            shell = shutil.which("sh") or "/bin/sh"
        else:
            raise RuntimeError(f"Unsupported terminal shell: {shell_choice}")
        master_fd, slave_fd = pty.openpty()
        os.set_blocking(master_fd, False)
        try:
            process = await asyncio.create_subprocess_exec(
                shell,
                "-i",
                cwd=str(root),
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=environment,
                start_new_session=True,
            )
        finally:
            os.close(slave_fd)
        return _UnixPtySession(process, master_fd)

    async def _forward_output(self, websocket: WebSocket, session: _WindowsPtySession | _UnixPtySession) -> None:
        while True:
            data = await session.read()
            if not data:
                break
            try:
                await websocket.send_text(json.dumps({"type": "output", "data": data}))
            except (WebSocketDisconnect, RuntimeError):
                break
