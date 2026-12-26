"""Persistent storage for approval-required Agent Mode tasks."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentTaskStore:
    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis"
            db_path = data_dir / "agent_tasks.sqlite3"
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
                    workspace_root TEXT NOT NULL,
                    status TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def save(self, task_id: str, workspace_root: str, status: str, state: dict[str, Any]) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_tasks (task_id, workspace_root, status, state_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    workspace_root = excluded.workspace_root,
                    status = excluded.status,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (task_id, workspace_root, status, json.dumps(state, ensure_ascii=False), _now()),
            )

    def delete(self, task_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM agent_tasks WHERE task_id = ?", (task_id,))

    def list(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT * FROM agent_tasks ORDER BY updated_at DESC").fetchall()
        return [
            {
                "task_id": row["task_id"],
                "workspace_root": row["workspace_root"],
                "status": row["status"],
                "state": json.loads(row["state_json"]),
            }
            for row in rows
        ]
