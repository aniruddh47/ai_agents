"""Workspace-bound development preview process manager."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.services.workspace_service import WorkspaceError, WorkspaceService
from backend.services.process_environment import sanitized_process_environment


@dataclass
class PreviewSession:
    process: asyncio.subprocess.Process
    workspace_id: str
    framework: str
    port: int
    started_at: float = field(default_factory=time.time)
    logs: list[str] = field(default_factory=list)
    reader: asyncio.Task | None = None


class LivePreviewService:
    max_log_lines = 500

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service
        self.sessions: dict[str, PreviewSession] = {}
        self._lock = asyncio.Lock()

    def detect(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id)
        manifest = root / "package.json"
        if not manifest.is_file():
            return {"available": False, "framework": "unknown", "command": None, "reason": "No package.json was found in this workspace."}
        try:
            package = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {"available": False, "framework": "unknown", "command": None, "reason": "package.json is invalid."}
        dependencies = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
        scripts = package.get("scripts", {}) if isinstance(package.get("scripts", {}), dict) else {}
        if "next" in dependencies:
            framework, script, flags = "Next.js", "dev", ["--hostname", "127.0.0.1"]
        elif "@angular/cli" in dependencies or "angular.json" in {item.name for item in root.iterdir()}:
            framework, script, flags = "Angular", "start" if "start" in scripts else "dev", ["--host", "127.0.0.1"]
        elif "react-scripts" in dependencies:
            framework, script, flags = "React", "start", []
        elif "vue" in dependencies:
            framework, script, flags = "Vue/Vite", "dev", ["--host", "127.0.0.1"]
        elif "vite" in dependencies:
            framework, script, flags = "Vite", "dev", ["--host", "127.0.0.1"]
        else:
            framework, script, flags = "Node project", "dev" if "dev" in scripts else "start", []
        if script not in scripts:
            return {"available": False, "framework": framework, "command": None, "reason": f"No `{script}` script is configured in package.json."}
        package_manager = "pnpm" if (root / "pnpm-lock.yaml").exists() else "yarn" if (root / "yarn.lock").exists() else "npm"
        executable = shutil.which(package_manager + (".cmd" if os.name == "nt" else "")) or shutil.which(package_manager)
        if not executable:
            return {"available": False, "framework": framework, "command": None, "reason": f"{package_manager} is not installed or is not available on PATH."}
        return {"available": True, "framework": framework, "package_manager": package_manager,
                "script": script, "flags": flags, "reason": None}

    async def start(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id)
        detected = self.detect(workspace_id)
        if not detected["available"]:
            raise WorkspaceError(detected["reason"] or "Preview is unavailable", code="preview_unavailable")
        async with self._lock:
            current = self.sessions.get(workspace_id)
            if current and current.process.returncode is None:
                return self.status(workspace_id)
            port = self._reserve_port()
            executable = shutil.which(detected["package_manager"] + (".cmd" if os.name == "nt" else "")) or shutil.which(detected["package_manager"])
            args = [executable, "run", detected["script"], "--", *detected["flags"]]
            if detected["framework"] == "React":
                args = [executable, "run", detected["script"], "--", "--port", str(port)]
            else:
                args += ["--port", str(port)]
            if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
                args = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", subprocess.list2cmdline(args)]
            environment = sanitized_process_environment()
            environment.update({"PORT": str(port), "BROWSER": "none", "HOST": "127.0.0.1"})
            kwargs: dict[str, Any] = {"cwd": str(root), "env": environment, "stdout": asyncio.subprocess.PIPE,
                                      "stderr": asyncio.subprocess.STDOUT}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            process = await asyncio.create_subprocess_exec(*args, **kwargs)
            session = PreviewSession(process, workspace_id, detected["framework"], port)
            self.sessions[workspace_id] = session
            session.reader = asyncio.create_task(self._capture(session))
            return self.status(workspace_id)

    async def stop(self, workspace_id: str) -> dict[str, Any]:
        self.workspace_service.root_for(workspace_id)
        session = self.sessions.get(workspace_id)
        if session and session.process.returncode is None:
            if os.name == "nt":
                await asyncio.to_thread(subprocess.run, ["taskkill", "/PID", str(session.process.pid), "/T", "/F"],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                session.process.terminate()
            try:
                await asyncio.wait_for(session.process.wait(), timeout=3)
            except asyncio.TimeoutError:
                session.process.kill()
                await session.process.wait()
        return self.status(workspace_id)

    async def stop_all(self) -> None:
        for workspace_id in list(self.sessions):
            try:
                await self.stop(workspace_id)
            except WorkspaceError:
                continue

    def status(self, workspace_id: str) -> dict[str, Any]:
        self.workspace_service.root_for(workspace_id)
        session = self.sessions.get(workspace_id)
        if not session:
            return {"status": "stopped", "framework": None, "port": None, "url": None, "logs": []}
        state = "running" if session.process.returncode is None else "error" if session.process.returncode else "stopped"
        return {"status": state, "framework": session.framework, "port": session.port,
                "url": f"http://127.0.0.1:{session.port}" if state == "running" else None,
                "exit_code": session.process.returncode, "logs": list(session.logs)}

    @staticmethod
    def _reserve_port() -> int:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            return int(listener.getsockname()[1])

    async def _capture(self, session: PreviewSession) -> None:
        if session.process.stdout is None:
            return
        while line := await session.process.stdout.readline():
            session.logs.append(line.decode("utf-8", errors="replace").rstrip()[:2_000])
            del session.logs[:-self.max_log_lines]
