"""Persistent storage for approval-required Agent Mode tasks."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    raise TypeError(f"Unsupported task state value: {type(value).__name__}")


class AgentTaskStore:
    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis"
            db_path = data_dir / "agent_tasks.sqlite3"
        self.db_path = Path(db_path)
        # No shared probe file and no silent switch to another database.
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            # One write transaction, so two processes cannot migrate at once
            # and a failure leaves the database as it was.
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(agent_tasks)")}
            legacy = bool(columns) and "workspace_root" not in columns
            if legacy:
                # Keep the old table and its rows untouched under a new name.
                connection.execute("ALTER TABLE agent_tasks RENAME TO agent_tasks_legacy")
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
            if legacy:
                self._copy_legacy_rows(connection)

    @staticmethod
    def _copy_legacy_rows(connection: sqlite3.Connection) -> None:
        """Copy old tasks that record which folder they belong to."""
        rows = connection.execute("SELECT task_id, status, state_json, updated_at FROM agent_tasks_legacy").fetchall()
        for row in rows:
            try:
                state = json.loads(row["state_json"])
                root = state.get("workspace_root") or state.get("workspace_path")
            except (ValueError, AttributeError):
                continue
            if not root:
                continue
            connection.execute(
                "INSERT INTO agent_tasks (task_id, workspace_root, status, state_json, updated_at) VALUES (?, ?, ?, ?, ?)",
                (row["task_id"], str(root), row["status"], row["state_json"], row["updated_at"]),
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
                (task_id, workspace_root, status, json.dumps(state, ensure_ascii=False, default=_json_default), _now()),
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
