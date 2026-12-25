"""Durable storage for resumable Mantis agent runs.

The run store is deliberately independent from the conversation database. It
contains enough information to replay a run, inspect its event timeline, and
reconcile an action after a worker crash without trusting in-memory state.
"""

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


RUN_STATUSES = {
    "queued",
    "running",
    "waiting_for_provider",
    "waiting_for_user",
    "waiting_for_approval",
    "paused",
    "completed",
    "failed",
    "cancelled",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunStore:
    """SQLite WAL store with append-only events and action journal records."""

    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            db_path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "runs.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except (OSError, PermissionError):
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "runs.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            # WAL is a database-level setting. Configure it once during store
            # initialization instead of reacquiring the journal lock on every
            # short-lived polling or state-update connection.
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    task TEXT NOT NULL,
                    status TEXT NOT NULL,
                    phase TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    heartbeat_at TEXT,
                    base_ref TEXT,
                    worktree_path TEXT,
                    budgets_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT,
                    state_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS run_events (
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    PRIMARY KEY (run_id, seq)
                );
                CREATE TABLE IF NOT EXISTS messages (
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    message_json TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    PRIMARY KEY (run_id, seq)
                );
                CREATE TABLE IF NOT EXISTS actions (
                    action_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT,
                    ts TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoints (
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    phase TEXT NOT NULL,
                    message_count INTEGER NOT NULL,
                    staged_json TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    PRIMARY KEY (run_id, seq)
                );
                CREATE TABLE IF NOT EXISTS plan_items (
                    run_id TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    item TEXT NOT NULL,
                    status TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    PRIMARY KEY (run_id, item_key)
                );
                """
            )

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(RunStore._sanitize(value), default=RunStore._encode, ensure_ascii=False)

    @staticmethod
    def _sanitize(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return RunStore._sanitize(value.model_dump(mode="json"))
        if isinstance(value, dict):
            return {str(key): RunStore._sanitize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [RunStore._sanitize(item) for item in value]
        if isinstance(value, tuple):
            return [RunStore._sanitize(item) for item in value]
        if isinstance(value, str):
            return redact_secrets(value)
        return value

    @staticmethod
    def _encode(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        if isinstance(value, str):
            return redact_secrets(value)
        raise TypeError(f"Unsupported run value: {type(value).__name__}")

    def save_state(self, state: dict[str, Any], *, phase: str = "") -> None:
        run_id = str(state["task_id"])
        now = utc_now()
        # ``status`` is the serialized task state and is authoritative. The
        # legacy ``run_status`` field may remain as a compatibility hint after
        # pause/resume and must never make a completed run look active.
        status = self._map_status(str(state.get("status", "running")))
        budgets = state.get("budgets") or {}
        payload = self._json(state)
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO runs(run_id, workspace_id, task, status, phase, created_at, updated_at,
                                 heartbeat_at, base_ref, worktree_path, budgets_json, error, state_json)
                VALUES (?, ?, ?, ?, ?, COALESCE((SELECT created_at FROM runs WHERE run_id = ?), ?), ?,
                        ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    workspace_id=excluded.workspace_id, task=excluded.task, status=excluded.status,
                    phase=excluded.phase, updated_at=excluded.updated_at, heartbeat_at=excluded.heartbeat_at,
                    base_ref=excluded.base_ref, worktree_path=excluded.worktree_path,
                    budgets_json=excluded.budgets_json, error=excluded.error, state_json=excluded.state_json
                """,
                (
                    run_id,
                    str(state.get("workspace_id", "")),
                    str(state.get("task", "")),
                    status,
                    phase or str(state.get("phase", "")),
                    run_id,
                    now,
                    now,
                    now,
                    state.get("base_ref"),
                    state.get("worktree_path") or state.get("workspace_path"),
                    self._json(budgets),
                    state.get("error"),
                    payload,
                ),
            )
        plan = state.get("checklist")
        if isinstance(plan, list):
            self.replace_plan(run_id, [item for item in plan if isinstance(item, dict)])

    @staticmethod
    def _map_status(status: str) -> str:
        return {
            "pending_plan": "waiting_for_user",
            "awaiting_user": "waiting_for_user",
            "pending_command": "waiting_for_approval",
            "pending_approval": "waiting_for_approval",
            "applied": "completed",
            "rejected": "completed",
        }.get(status, status if status in RUN_STATUSES else "running")

    def get_state(self, run_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT state_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return None
        try:
            value = json.loads(row["state_json"])
            return value if isinstance(value, dict) else None
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    def list_runs(self, workspace_id: str | None = None, conversation_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT state_json FROM runs ORDER BY updated_at DESC").fetchall()
        states: list[dict[str, Any]] = []
        for row in rows:
            try:
                value = json.loads(row["state_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(value, dict):
                continue
            if workspace_id and value.get("workspace_id") != workspace_id:
                continue
            if conversation_id and value.get("conversation_id") != conversation_id:
                continue
            states.append(value)
        return states

    def set_status(self, run_id: str, status: str, *, phase: str = "", error: str | None = None) -> None:
        if status not in RUN_STATUSES:
            raise ValueError(f"Unsupported run status: {status}")
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT state_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            state: dict[str, Any] = {}
            if row:
                try:
                    loaded = json.loads(row["state_json"] or "{}")
                    if isinstance(loaded, dict):
                        state = loaded
                except (TypeError, ValueError, json.JSONDecodeError):
                    state = {}
            # The API reads the serialized state while the supervisor reads the
            # relational status. Keep both projections synchronized so a crash
            # recovery/requeue cannot leave the UI stuck on the old status.
            state["status"] = status
            if phase:
                state["phase"] = phase
            if error is not None:
                state["error"] = redact_secrets(error)
            elif status not in {"failed", "waiting_for_provider"}:
                state.pop("error", None)
            connection.execute(
                "UPDATE runs SET status = ?, phase = ?, error = ?, state_json = ?, updated_at = ? WHERE run_id = ?",
                (status, phase, redact_secrets(error) if error else None, self._json(state), utc_now(), run_id),
            )

    def heartbeat(self, run_id: str, *, phase: str = "") -> None:
        now = utc_now()
        with self._lock, self._connect() as connection:
            connection.execute("UPDATE runs SET heartbeat_at = ?, updated_at = ?, phase = ? WHERE run_id = ?", (now, now, phase, run_id))

    def status(self, run_id: str) -> str | None:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return str(row["status"]) if row else None

    def stale_runs(self, age_seconds: float = 15.0) -> list[str]:
        cutoff = datetime.now(timezone.utc).timestamp() - age_seconds
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT run_id, heartbeat_at FROM runs WHERE status IN ('running', 'waiting_for_provider')").fetchall()
        result: list[str] = []
        for row in rows:
            try:
                timestamp = datetime.fromisoformat(str(row["heartbeat_at"] or "")).timestamp()
            except ValueError:
                timestamp = 0
            if timestamp < cutoff:
                result.append(str(row["run_id"]))
        return result

    def append_event(self, run_id: str, event_type: str, payload: Any) -> int:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM run_events WHERE run_id = ?", (run_id,)).fetchone()
            sequence = int(row["next_seq"])
            connection.execute("INSERT INTO run_events(run_id, seq, type, payload_json, ts) VALUES (?, ?, ?, ?, ?)", (run_id, sequence, event_type, self._json(payload), utc_now()))
        return sequence

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT seq, type, payload_json, ts FROM run_events WHERE run_id = ? AND seq > ? ORDER BY seq", (run_id, after)).fetchall()
        result = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {"error": "invalid event payload"}
            result.append({"seq": row["seq"], "type": row["type"], "payload": payload, "ts": row["ts"]})
        return result

    def record_message(self, run_id: str, role: str, message: dict[str, Any]) -> int:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM messages WHERE run_id = ?", (run_id,)).fetchone()
            sequence = int(row["next_seq"])
            connection.execute("INSERT INTO messages(run_id, seq, role, message_json, ts) VALUES (?, ?, ?, ?, ?)", (run_id, sequence, role, self._json(message), utc_now()))
        return sequence

    def messages(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT role, message_json FROM messages WHERE run_id = ? ORDER BY seq", (run_id,)).fetchall()
        result = []
        for row in rows:
            try:
                message = json.loads(row["message_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                message = {"content": "[invalid persisted message]"}
            result.append({"role": row["role"], "message": message})
        return result

    def start_action(self, action_id: str, run_id: str, tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            existing = connection.execute("SELECT status, result_json FROM actions WHERE action_id = ?", (action_id,)).fetchone()
            if existing:
                result = None
                if existing["result_json"]:
                    try:
                        result = json.loads(existing["result_json"])
                    except (TypeError, ValueError, json.JSONDecodeError):
                        result = {"error": "invalid saved action result"}
                return {"status": existing["status"], "result": result}
            connection.execute("INSERT INTO actions(action_id, run_id, tool, args_json, status, ts) VALUES (?, ?, ?, ?, 'intended', ?)", (action_id, run_id, tool, self._json(args), utc_now()))
        return None

    def finish_action(self, action_id: str, status: str, result: Any) -> None:
        if status not in {"done", "failed", "unknown"}:
            raise ValueError(f"Unsupported action status: {status}")
        with self._lock, self._connect() as connection:
            connection.execute("UPDATE actions SET status = ?, result_json = ?, ts = ? WHERE action_id = ?", (status, self._json(result), utc_now(), action_id))

    def actions(self, run_id: str) -> list[dict[str, Any]]:
        """Return the action journal in execution order for diagnostics/tests."""
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT action_id, tool, args_json, status, result_json, ts "
                "FROM actions WHERE run_id = ? ORDER BY ts, action_id",
                (run_id,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                args = json.loads(row["args_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                args = {}
            try:
                saved_result = json.loads(row["result_json"]) if row["result_json"] else None
            except (TypeError, ValueError, json.JSONDecodeError):
                saved_result = {"error": "invalid saved action result"}
            result.append(
                {
                    "action_id": row["action_id"],
                    "tool": row["tool"],
                    "args": args,
                    "status": row["status"],
                    "result": saved_result,
                    "ts": row["ts"],
                }
            )
        return result

    def checkpoint(self, run_id: str, phase: str, message_count: int, staged: Any) -> int:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM checkpoints WHERE run_id = ?", (run_id,)).fetchone()
            sequence = int(row["next_seq"])
            connection.execute("INSERT INTO checkpoints(run_id, seq, phase, message_count, staged_json, ts) VALUES (?, ?, ?, ?, ?, ?)", (run_id, sequence, phase, message_count, self._json(staged), utc_now()))
        return sequence

    def latest_staged(self, run_id: str) -> dict[str, dict[str, str]]:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT staged_json FROM checkpoints WHERE run_id = ? ORDER BY seq DESC LIMIT 1", (run_id,)).fetchone()
        if not row:
            return {}
        try:
            value = json.loads(row["staged_json"])
            return value if isinstance(value, dict) else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}

    def replace_plan(self, run_id: str, items: list[dict[str, str]]) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM plan_items WHERE run_id = ?", (run_id,))
            connection.executemany("INSERT INTO plan_items(run_id, item_key, item, status, ts) VALUES (?, ?, ?, ?, ?)", [(run_id, str(index), str(item.get("item", "")), str(item.get("status", "pending")), utc_now()) for index, item in enumerate(items)])
