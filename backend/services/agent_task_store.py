"""Persistent local storage for Mantis Agent tasks and approved changes."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.core.security import redact_secrets


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentTaskStore:
    """Stores Agent state locally so approval and undo survive restarts."""

    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            db_path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "agent_tasks.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except (OSError, PermissionError):
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "agent_tasks.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_tasks (
                    task_id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    workspace_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    state_json TEXT NOT NULL
                )
                """
            )

    def save(self, state: dict[str, Any]) -> None:
        task_id = str(state["task_id"])
        conversation_id = state.get("conversation_id")
        workspace_id = str(state.get("workspace_id", ""))
        updated_at = _now()
        state["_updated_at"] = updated_at
        payload = json.dumps(state, default=self._encode, ensure_ascii=False)
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_tasks(task_id, conversation_id, workspace_id, status, updated_at, state_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    conversation_id=excluded.conversation_id,
                    workspace_id=excluded.workspace_id,
                    status=excluded.status,
                    updated_at=excluded.updated_at,
                    state_json=excluded.state_json
                """,
                (task_id, conversation_id, workspace_id, state.get("status", "failed"), updated_at, payload),
            )

    def load_all(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT state_json FROM agent_tasks ORDER BY updated_at DESC").fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                value = json.loads(row["state_json"])
                if isinstance(value, dict):
                    result.append(value)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        return result

    @staticmethod
    def _encode(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        if isinstance(value, str):
            return redact_secrets(value)
        raise TypeError(f"Unsupported task state value: {type(value).__name__}")
