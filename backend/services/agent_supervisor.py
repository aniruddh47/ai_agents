"""Supervisor for one isolated worker process per durable Agent run."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from backend.services.run_store import RunStore


class AgentWorkerSupervisor:
    _BASE_ENVIRONMENT = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA",
        "APPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "PYTHONPATH", "VIRTUAL_ENV",
        "LANG", "LC_ALL", "APP_ENV", "MODEL_PROVIDER", "DEFAULT_MODEL_PROFILE",
        "MODEL_TIMEOUT", "MODEL_MAX_RETRIES", "MANTIS_AGENT_MAX_TOKENS", "ALLOW_PAID_MODELS", "MANTIS_WORKSPACE_ROOTS",
        "MANTIS_ALLOWED_ORIGINS", "DEVELOPMENT_AGENT_PROVIDER", "DEVELOPMENT_AGENT_MODEL",
        "ANTHROPIC_LIVE_CALLS_ENABLED", "ANTHROPIC_MODEL_ROUTING", "ANTHROPIC_OPUS_REQUIRE_APPROVAL",
        "ANTHROPIC_CROSS_PROVIDER_FALLBACK", "ANTHROPIC_MAX_REQUEST_COST_USD",
        "ANTHROPIC_MAX_SESSION_COST_USD", "ANTHROPIC_MAX_DAILY_COST_USD", "ANTHROPIC_MAX_TOTAL_COST_USD",
        "ANTHROPIC_PROMPT_CACHING_ENABLED", "ANTHROPIC_PROMPT_CACHE_MIN_TOKENS",
    }

    def __init__(self, run_store: RunStore, *, enabled: bool = True, heartbeat_timeout: float = 15.0, monitor_interval: float = 5.0):
        self.run_store = run_store
        self.enabled = enabled
        self.heartbeat_timeout = heartbeat_timeout
        self.monitor_interval = monitor_interval
        self.processes: dict[str, subprocess.Popen[Any]] = {}
        self._log_handles: dict[str, Any] = {}
        self._monitor_task: asyncio.Task[None] | None = None

    @staticmethod
    def _python_executable() -> str:
        """Use the project's virtualenv for workers when it is available.

        The API can be launched by a different Python installation (for
        example a system Python or a stale development server). Workers must
        still use the environment that contains the project's dependencies.
        """
        root = Path(__file__).resolve().parents[2]
        relative = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
        candidate = root / ".venv" / relative
        return str(candidate) if candidate.is_file() else sys.executable

    @staticmethod
    def _worker_log_path(run_id: str) -> Path:
        safe_run_id = "".join(character if character.isalnum() or character in "-_" else "_" for character in run_id)
        return Path(tempfile.gettempdir()) / f"mantis-worker-{safe_run_id}.log"

    def start(self, run_id: str) -> None:
        if not self.enabled:
            return
        current = self.processes.get(run_id)
        if current is not None and current.poll() is None:
            return
        old_log = self._log_handles.pop(run_id, None)
        if old_log is not None:
            old_log.close()
        # Do not inherit arbitrary process secrets. The worker loads the
        # approved provider configuration itself; test-only worker controls
        # are explicitly namespaced and passed through below.
        environment = {
            key: value
            for key, value in os.environ.items()
            if key in self._BASE_ENVIRONMENT or key.startswith("MANTIS_WORKER_")
        }
        # Only a trusted backend worker receives the provider credential, and
        # only when live Anthropic execution is explicitly enabled. Agent
        # commands still receive a secret-free environment in AgentCommandService.
        if environment.get("ANTHROPIC_LIVE_CALLS_ENABLED", "").lower() == "true" and os.environ.get("ANTHROPIC_API_KEY"):
            environment["ANTHROPIC_API_KEY"] = os.environ["ANTHROPIC_API_KEY"]
        environment["MANTIS_RUN_DB_PATH"] = str(self.run_store.db_path)
        command = [self._python_executable(), "-m", "backend.worker", run_id]
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        log_handle = self._worker_log_path(run_id).open("ab")
        try:
            process = subprocess.Popen(
                command,
                cwd=str(Path(__file__).resolve().parents[2]),
                env=environment,
                creationflags=creationflags,
                stdout=log_handle,
                stderr=log_handle,
            )
        except Exception:
            log_handle.close()
            raise
        self._log_handles[run_id] = log_handle
        self.processes[run_id] = process

    def stop(self, run_id: str) -> None:
        process = self.processes.pop(run_id, None)
        if process is None:
            return
        try:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False, capture_output=True)
                else:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        finally:
            log_handle = self._log_handles.pop(run_id, None)
            if log_handle is not None:
                log_handle.close()

    def recover(self) -> None:
        if not self.enabled:
            return
        for state in self.run_store.list_runs():
            run_id = str(state.get("task_id", ""))
            if run_id and state.get("status") in {"running", "waiting_for_provider"}:
                if state.get("status") == "waiting_for_provider" and float(state.get("next_retry_at", 0) or 0) > time.time():
                    continue
                self.run_store.set_status(run_id, "queued", phase="requeued after backend restart")
                self.start(run_id)

    def start_monitor(self) -> None:
        if self.enabled and self._monitor_task is None:
            self._monitor_task = asyncio.create_task(self._monitor())

    async def _monitor(self) -> None:
        while True:
            await asyncio.sleep(self.monitor_interval)
            for run_id in self.run_store.stale_runs(self.heartbeat_timeout):
                state = self.run_store.get_state(run_id) or {}
                if state.get("status") == "waiting_for_provider" and float(state.get("next_retry_at", 0) or 0) > time.time():
                    continue
                self.stop(run_id)
                self.run_store.set_status(run_id, "queued", phase="worker heartbeat lost; requeued")
                self.start(run_id)

    async def shutdown(self) -> None:
        if self._monitor_task:
            self._monitor_task.cancel()
            await asyncio.gather(self._monitor_task, return_exceptions=True)
            self._monitor_task = None
        for run_id in list(self.processes):
            self.stop(run_id)
