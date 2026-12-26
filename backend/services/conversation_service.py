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
from backend.core.security import redact_secrets


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redact(value: str) -> str:
    return redact_secrets(value)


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
                # The history screen is a database browser.  An omitted
                # workspace filter must therefore mean "all persisted chats",
                # not only the small subset that has no workspace binding.
                rows = connection.execute("SELECT * FROM conversations ORDER BY updated_at DESC").fetchall()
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

    def rebind_workspace(self, conversation_id: str, workspace_id: str) -> Conversation:
        """Rebind a persisted conversation after workspace registration restarts.

        The caller must first prove the conversation is bound to a persisted,
        workspace-scoped proposal before using this recovery operation.
        """
        with self._lock, self._connect() as connection:
            updated = connection.execute(
                "UPDATE conversations SET workspace_id = ?, updated_at = ? WHERE conversation_id = ?",
                (workspace_id, _now(), conversation_id),
            ).rowcount
            if not updated:
                raise KeyError(conversation_id)
        return self.get(conversation_id)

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

    def get_for_workspace(self, conversation_id: str, workspace_id: str | None) -> Conversation:
        """Load a conversation only when its workspace binding matches.

        A conversation is a capability-scoped record, not a global prompt cache.
        Callers must validate the binding before using its messages as model input.
        """
        conversation = self.get(conversation_id)
        if conversation.workspace_id != workspace_id:
            raise KeyError("conversation_workspace_mismatch")
        return conversation

    def relevant_messages(
        self,
        conversation_id: str | None,
        workspace_id: str | None,
        *,
        current_message: str = "",
        supplied: list[dict[str, str]] | None = None,
        max_messages: int | None = None,
        max_chars: int | None = None,
    ) -> list[dict[str, str]]:
        """Return deterministic, redacted, bounded history for one request.

        Persisted history is authoritative when a conversation ID is supplied.
        Client-supplied history is only used to cover the small race between the
        UI's append request and its subsequent chat/agent request. Exact duplicate
        messages and the current prompt are removed.
        """
        message_limit = max_messages or int(os.environ.get("MANTIS_HISTORY_MAX_MESSAGES", "20"))
        char_limit = max_chars or int(os.environ.get("MANTIS_HISTORY_MAX_CHARS", "12000"))
        persisted: list[dict[str, str]] = []
        if conversation_id:
            conversation = self.get_for_workspace(conversation_id, workspace_id)
            persisted = [{"role": item.role, "content": _redact(item.content)} for item in conversation.messages]
        candidates = persisted + [
            {"role": item.get("role", "user"), "content": _redact(str(item.get("content", "")))}
            for item in (supplied or [])
            if item.get("role") in {"user", "assistant"} and str(item.get("content", "")).strip()
        ]
        current = " ".join(current_message.strip().split())
        seen: set[tuple[str, str]] = set()
        unique: list[dict[str, str]] = []
        for item in candidates:
            content = item["content"].strip()
            key = (item["role"], content)
            if not content or key in seen:
                continue
            if current and " ".join(content.split()) == current:
                continue
            seen.add(key)
            unique.append({"role": item["role"], "content": content})
        selected: list[dict[str, str]] = []
        used = 0
        for item in reversed(unique):
            remaining = char_limit - used
            if remaining <= 0:
                break
            content = item["content"][:remaining]
            selected.append({"role": item["role"], "content": content})
            used += len(content)
            if len(selected) >= message_limit:
                break
        return list(reversed(selected))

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
