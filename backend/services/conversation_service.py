"""Local SQLite conversation history for the Mantis desktop client."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from backend.agents.development.schemas import Conversation, ConversationMessage


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redact(value: str) -> str:
    return re.sub(r"(?i)(gsk_[A-Za-z0-9_-]+|(?:api[_-]?key|token|secret)\s*[:=]\s*['\"]?[^\s'\"]+)", "[redacted]", value)


class ConversationService:
    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis"
            db_path = data_dir / "conversations.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except (OSError, PermissionError):
            # Restricted test runners may not expose LOCALAPPDATA. The desktop
            # build uses the normal per-user directory; this fallback keeps
            # startup non-fatal without writing into the target repository.
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "conversations.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    workspace_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    message_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    model TEXT,
                    usage_json TEXT NOT NULL,
                    latency_ms REAL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def create(self, title: str, workspace_id: str | None = None) -> Conversation:
        conversation_id = uuid.uuid4().hex
        timestamp = _now()
        with self._lock, self._connect() as connection:
            connection.execute("INSERT INTO conversations VALUES (?, ?, ?, ?, ?)", (conversation_id, title.strip(), workspace_id, timestamp, timestamp))
        return self.get(conversation_id)

    def list(self, workspace_id: str | None = None) -> list[Conversation]:
        with self._lock, self._connect() as connection:
            if workspace_id is None:
                rows = connection.execute("SELECT * FROM conversations WHERE workspace_id IS NULL ORDER BY updated_at DESC").fetchall()
            else:
                rows = connection.execute("SELECT * FROM conversations WHERE workspace_id = ? ORDER BY updated_at DESC", (workspace_id,)).fetchall()
        return [self._from_row(row, []) for row in rows]

    def get(self, conversation_id: str) -> Conversation:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM conversations WHERE conversation_id = ?", (conversation_id,)).fetchone()
            if row is None:
                raise KeyError(conversation_id)
            messages = connection.execute("SELECT * FROM conversation_messages WHERE conversation_id = ? ORDER BY created_at", (conversation_id,)).fetchall()
        return self._from_row(row, [self._message_from_row(item) for item in messages])

    def rename(self, conversation_id: str, title: str) -> Conversation:
        with self._lock, self._connect() as connection:
            updated = connection.execute("UPDATE conversations SET title = ?, updated_at = ? WHERE conversation_id = ?", (title.strip(), _now(), conversation_id)).rowcount
            if not updated:
                raise KeyError(conversation_id)
        return self.get(conversation_id)

    def delete(self, conversation_id: str) -> None:
        with self._lock, self._connect() as connection:
            deleted = connection.execute("DELETE FROM conversations WHERE conversation_id = ?", (conversation_id,)).rowcount
            if not deleted:
                raise KeyError(conversation_id)

    def clear(self, conversation_id: str) -> Conversation:
        with self._lock, self._connect() as connection:
            exists = connection.execute("SELECT 1 FROM conversations WHERE conversation_id = ?", (conversation_id,)).fetchone()
            if exists is None:
                raise KeyError(conversation_id)
            connection.execute("DELETE FROM conversation_messages WHERE conversation_id = ?", (conversation_id,))
            connection.execute("UPDATE conversations SET updated_at = ? WHERE conversation_id = ?", (_now(), conversation_id))
        return self.get(conversation_id)

    def append(self, conversation_id: str, message: ConversationMessage) -> Conversation:
        with self._lock, self._connect() as connection:
            if connection.execute("SELECT 1 FROM conversations WHERE conversation_id = ?", (conversation_id,)).fetchone() is None:
                raise KeyError(conversation_id)
            connection.execute(
                "INSERT INTO conversation_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (message.message_id, conversation_id, message.role, _redact(message.content), message.model, json.dumps(message.usage), message.latency_ms, message.created_at.isoformat()),
            )
            connection.execute("UPDATE conversations SET updated_at = ? WHERE conversation_id = ?", (_now(), conversation_id))
        return self.get(conversation_id)

    @staticmethod
    def _from_row(row: sqlite3.Row, messages: list[ConversationMessage]) -> Conversation:
        return Conversation(
            conversation_id=row["conversation_id"],
            title=row["title"],
            workspace_id=row["workspace_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            messages=messages,
        )

    @staticmethod
    def _message_from_row(row: sqlite3.Row) -> ConversationMessage:
        return ConversationMessage(
            message_id=row["message_id"],
            role=row["role"],
            content=row["content"],
            model=row["model"],
            usage=json.loads(row["usage_json"]),
            latency_ms=row["latency_ms"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )
