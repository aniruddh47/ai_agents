"""PostgreSQL implementations of Mantis persistent services."""

from __future__ import annotations

import hashlib
import uuid
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.agents.development.schemas import (
    AgentCommand,
    AgentCommandResult,
    ChangeSet,
    Conversation,
    ConversationMessage,
    MemoryProposal,
    MemoryProposalRequest,
    ProposedChange,
    SearchResult,
)
from backend.core.security import redact_secrets
from backend.services.code_index_service import CodeIndexError, CodeIndexService
from backend.services.memory_service import MemoryError
from backend.services.postgres_database import PostgresDatabase
from backend.services.workspace_service import WorkspaceError, WorkspaceService
from backend.services.checkpoint_service import CheckpointFile, Checkpoint, content_hash

MAX_MEMORY_CONTEXT_CHARS = 8_000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _workspace_key(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).casefold().encode("utf-8")).hexdigest()


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class PostgresConversationService:
    def __init__(self, database: PostgresDatabase):
        self.database = database

    def create(self, title: str, workspace_id: str | None = None) -> Conversation:
        conversation_id = uuid.uuid4().hex
        timestamp = _now()
        with self.database.connection() as connection:
            connection.execute(
                "INSERT INTO conversations VALUES (%s, %s, %s, %s, %s)",
                (conversation_id, title.strip(), workspace_id, timestamp, timestamp),
            )
        return self.get(conversation_id)

    def list(self, workspace_id: str | None = None) -> list[Conversation]:
        with self.database.connection() as connection:
            if workspace_id is None:
                rows = connection.execute(
                    "SELECT * FROM conversations ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM conversations WHERE workspace_id = %s ORDER BY updated_at DESC",
                    (workspace_id,),
                ).fetchall()
        return [self._from_row(row, []) for row in rows]

    def get(self, conversation_id: str) -> Conversation:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT * FROM conversations WHERE conversation_id = %s", (conversation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
            messages = connection.execute(
                "SELECT * FROM conversation_messages WHERE conversation_id = %s ORDER BY created_at",
                (conversation_id,),
            ).fetchall()
        return self._from_row(row, [self._message_from_row(item) for item in messages])

    def rebind_workspace(self, conversation_id: str, workspace_id: str) -> Conversation:
        """Rebind a persisted conversation after workspace registration recovery."""
        with self.database.connection() as connection:
            row = connection.execute(
                """
                UPDATE conversations
                SET workspace_id = %s, updated_at = %s
                WHERE conversation_id = %s
                RETURNING conversation_id
                """,
                (workspace_id, _now(), conversation_id),
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
        return self.get(conversation_id)

    def get_for_workspace(self, conversation_id: str, workspace_id: str | None) -> Conversation:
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
        """Return bounded, redacted conversation history with SQLite parity."""
        message_limit = max_messages or int(os.environ.get("MANTIS_HISTORY_MAX_MESSAGES", "20"))
        char_limit = max_chars or int(os.environ.get("MANTIS_HISTORY_MAX_CHARS", "12000"))
        persisted: list[dict[str, str]] = []
        if conversation_id:
            conversation = self.get_for_workspace(conversation_id, workspace_id)
            persisted = [
                {"role": item.role, "content": redact_secrets(item.content)}
                for item in conversation.messages
            ]
        candidates = persisted + [
            {"role": item.get("role", "user"), "content": redact_secrets(str(item.get("content", "")))}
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

    def rename(self, conversation_id: str, title: str) -> Conversation:
        with self.database.connection() as connection:
            row = connection.execute(
                "UPDATE conversations SET title = %s, updated_at = %s WHERE conversation_id = %s RETURNING conversation_id",
                (title.strip(), _now(), conversation_id),
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
        return self.get(conversation_id)

    def delete(self, conversation_id: str) -> None:
        with self.database.connection() as connection:
            row = connection.execute(
                "DELETE FROM conversations WHERE conversation_id = %s RETURNING conversation_id",
                (conversation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)

    def clear(self, conversation_id: str) -> Conversation:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM conversations WHERE conversation_id = %s", (conversation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
            connection.execute(
                "DELETE FROM conversation_messages WHERE conversation_id = %s", (conversation_id,)
            )
            connection.execute(
                "UPDATE conversations SET updated_at = %s WHERE conversation_id = %s",
                (_now(), conversation_id),
            )
        return self.get(conversation_id)

    def append(self, conversation_id: str, message: ConversationMessage) -> Conversation:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM conversations WHERE conversation_id = %s", (conversation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
            connection.execute(
                """
                INSERT INTO conversation_messages (
                    message_id, conversation_id, role, content, model, usage_json, latency_ms, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                """,
                (
                    message.message_id,
                    conversation_id,
                    message.role,
                    redact_secrets(message.content),
                    message.model,
                    json.dumps(message.usage),
                    message.latency_ms,
                    message.created_at,
                ),
            )
            connection.execute(
                "UPDATE conversations SET updated_at = %s WHERE conversation_id = %s",
                (_now(), conversation_id),
            )
        return self.get(conversation_id)

    @staticmethod
    def _from_row(row: dict[str, Any], messages: list[ConversationMessage]) -> Conversation:
        return Conversation(
            conversation_id=row["conversation_id"],
            title=row["title"],
            workspace_id=row["workspace_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            messages=messages,
        )

    @staticmethod
    def _message_from_row(row: dict[str, Any]) -> ConversationMessage:
        return ConversationMessage(
            message_id=row["message_id"],
            role=row["role"],
            content=row["content"],
            model=row["model"],
            usage=row["usage_json"],
            latency_ms=row["latency_ms"],
            created_at=row["created_at"],
        )


class PostgresMemoryService:
    def __init__(self, workspace_service: WorkspaceService, database: PostgresDatabase):
        self.workspace_service = workspace_service
        self.database = database

    def _workspace_key(self, workspace_id: str) -> tuple[str, Path]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        return _workspace_key(root), root

    def read(self, workspace_id: str) -> tuple[str, list[str]]:
        _, root = self._workspace_key(workspace_id)
        path = root / ".mantis" / "memory.md"
        if not path.is_file():
            return "", []
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise MemoryError("Project memory could not be read", code="memory_read_failed") from exc
        return content, self._entries(content)

    def list_proposals(self, workspace_id: str, *, include_resolved: bool = False) -> list[MemoryProposal]:
        key, _ = self._workspace_key(workspace_id)
        with self.database.connection() as connection:
            if include_resolved:
                rows = connection.execute(
                    "SELECT * FROM memory_proposals WHERE workspace_key = %s ORDER BY created_at DESC",
                    (key,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM memory_proposals WHERE workspace_key = %s AND status = 'pending' ORDER BY created_at DESC",
                    (key,),
                ).fetchall()
        return [self._proposal(row) for row in rows]

    def propose(self, workspace_id: str, payload: MemoryProposalRequest) -> MemoryProposal:
        key, _ = self._workspace_key(workspace_id)
        fact = payload.fact.strip()
        reason = payload.reason.strip()
        existing_fact = payload.existing_fact.strip() if payload.existing_fact else None
        if redact_secrets(fact) != fact or redact_secrets(reason) != reason:
            raise MemoryError("Secrets cannot be stored in project memory", code="memory_secret")
        _, entries = self.read(workspace_id)
        normalized = {" ".join(item.lower().split()): item for item in entries}
        normalized_fact = " ".join(fact.lower().split())
        if payload.action == "add" and normalized_fact in normalized:
            raise MemoryError("This fact already exists in project memory", code="memory_duplicate")
        if payload.action != "add":
            target = " ".join((existing_fact or fact).lower().split())
            if target not in normalized:
                raise MemoryError("The referenced project fact no longer exists", code="memory_fact_not_found")
            if payload.action == "update" and normalized_fact in normalized and normalized_fact != target:
                raise MemoryError("The proposed fact already exists in project memory", code="memory_duplicate")
        with self.database.connection() as connection:
            existing = connection.execute(
                """
                SELECT proposal_id FROM memory_proposals
                WHERE workspace_key = %s AND status = 'pending'
                  AND action = %s AND fact = %s AND COALESCE(existing_fact, '') = %s
                """,
                (key, payload.action, fact, existing_fact or ""),
            ).fetchone()
            if existing:
                raise MemoryError("This fact already has a pending memory proposal", code="memory_duplicate")
            proposal_id = uuid.uuid4().hex
            connection.execute(
                """
                INSERT INTO memory_proposals (
                    proposal_id, workspace_key, workspace_id, action, fact, reason,
                    existing_fact, status, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', %s)
                """,
                (proposal_id, key, workspace_id, payload.action, fact, reason, existing_fact, _now()),
            )
            row = connection.execute(
                "SELECT * FROM memory_proposals WHERE proposal_id = %s", (proposal_id,)
            ).fetchone()
        return self._proposal(row)

    def approve(self, workspace_id: str, proposal_id: str) -> MemoryProposal:
        key, _ = self._workspace_key(workspace_id)
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT * FROM memory_proposals WHERE proposal_id = %s AND workspace_key = %s",
                (proposal_id, key),
            ).fetchone()
            if row is None:
                raise MemoryError("Unknown memory proposal", code="memory_proposal_not_found")
            if row["status"] != "pending":
                raise MemoryError("Memory proposal is no longer pending", code="memory_proposal_resolved")
            proposal = self._proposal(row)
            content, entries = self.read(workspace_id)
            updated = self._apply(content, entries, proposal)
            self._write(workspace_id, updated)
            connection.execute(
                "UPDATE memory_proposals SET status = 'approved', resolved_at = %s WHERE proposal_id = %s",
                (_now(), proposal_id),
            )
            row = connection.execute(
                "SELECT * FROM memory_proposals WHERE proposal_id = %s", (proposal_id,)
            ).fetchone()
        return self._proposal(row)

    def reject(self, workspace_id: str, proposal_id: str) -> MemoryProposal:
        key, _ = self._workspace_key(workspace_id)
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT * FROM memory_proposals WHERE proposal_id = %s AND workspace_key = %s",
                (proposal_id, key),
            ).fetchone()
            if row is None:
                raise MemoryError("Unknown memory proposal", code="memory_proposal_not_found")
            if row["status"] != "pending":
                raise MemoryError("Memory proposal is no longer pending", code="memory_proposal_resolved")
            connection.execute(
                "UPDATE memory_proposals SET status = 'rejected', resolved_at = %s WHERE proposal_id = %s",
                (_now(), proposal_id),
            )
            row = connection.execute(
                "SELECT * FROM memory_proposals WHERE proposal_id = %s", (proposal_id,)
            ).fetchone()
        return self._proposal(row)

    async def extract(
        self,
        gateway: Any,
        workspace_id: str,
        *,
        task: str,
        answer: str,
        context: str,
        profile: str,
    ) -> tuple[list[MemoryProposal], str | None]:
        if not task.strip() or not answer.strip():
            return [], None
        prompt = (
            "Extract only durable project facts explicitly supported by the task, answer, or context. "
            "Do not infer preferences, include secrets, or repeat existing memory. Return JSON with "
            "a proposals array containing action, fact, reason, and existing_fact where applicable."
        )
        try:
            response = await gateway.complete(
                [{"role": "system", "content": prompt}, {"role": "user", "content": f"Task:\n{task[:12000]}\nAnswer:\n{answer[:12000]}\nContext:\n{context[:12000]}"}],
                profile=profile, response_format={"type": "json_object"}, allow_fallback=True,
            )
            raw = response.structured_data
            if raw is None:
                raw = json.loads(response.content)
            candidates = raw.get("proposals", []) if isinstance(raw, dict) else []
        except Exception as exc:
            return [], f"Memory proposal extraction failed: {type(exc).__name__}"
        proposals: list[MemoryProposal] = []
        for candidate in candidates[:10]:
            try:
                proposals.append(self.propose(workspace_id, MemoryProposalRequest.model_validate(candidate)))
            except (MemoryError, ValueError):
                continue
        return proposals, None

    @staticmethod
    def _entries(content: str) -> list[str]:
        return [
            line.strip()[2:].strip()
            for line in content.splitlines()
            if line.strip().startswith(("- ", "* ")) and line.strip()[2:].strip()
        ]

    @staticmethod
    def _apply(content: str, entries: list[str], proposal: MemoryProposal) -> str:
        if proposal.action == "add":
            if not content.strip():
                return f"# Project Memory\n\n- {proposal.fact}\n"
            separator = "" if content.endswith("\n") else "\n"
            return f"{content}{separator}- {proposal.fact}\n"
        target = " ".join((proposal.existing_fact or proposal.fact).lower().split())
        lines = content.splitlines(keepends=True)
        for index, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith(("- ", "* ")) and " ".join(stripped[2:].lower().split()) == target:
                if proposal.action == "remove":
                    del lines[index]
                else:
                    lines[index] = f"- {proposal.fact}{'' if line.endswith(chr(10)) else chr(10)}"
                return "".join(lines)
        raise MemoryError("The referenced project fact no longer exists", code="memory_fact_not_found")

    def _write(self, workspace_id: str, content: str) -> None:
        _, root = self._workspace_key(workspace_id)
        path = root / ".mantis" / "memory.md"
        try:
            if path.exists():
                self.workspace_service.save_file(workspace_id, ".mantis/memory.md", content)
            else:
                self.workspace_service.create_file(workspace_id, ".mantis/memory.md", content)
        except (OSError, WorkspaceError) as exc:
            raise MemoryError("Project memory could not be updated", code="memory_write_failed") from exc

    @staticmethod
    def _proposal(row: dict[str, Any]) -> MemoryProposal:
        return MemoryProposal(
            proposal_id=row["proposal_id"],
            workspace_key=row["workspace_key"],
            action=row["action"],
            fact=row["fact"],
            reason=row["reason"],
            existing_fact=row["existing_fact"],
            status=row["status"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )


class PostgresAgentTaskStore:
    def __init__(self, database: PostgresDatabase):
        self.database = database

    def save(self, task_id: str, workspace_root: str, status: str, state: dict[str, Any]) -> None:
        with self.database.connection() as connection:
            connection.execute(
                """
                INSERT INTO agent_tasks (task_id, workspace_root, status, state_json, updated_at)
                VALUES (%s, %s, %s, %s::jsonb, %s)
                ON CONFLICT(task_id) DO UPDATE SET
                    workspace_root = EXCLUDED.workspace_root,
                    status = EXCLUDED.status,
                    state_json = EXCLUDED.state_json,
                    updated_at = EXCLUDED.updated_at
                """,
                (task_id, workspace_root, status, json.dumps(state), _now()),
            )

    def delete(self, task_id: str) -> None:
        with self.database.connection() as connection:
            connection.execute("DELETE FROM agent_tasks WHERE task_id = %s", (task_id,))

    def list(self) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT task_id, workspace_root, status, state_json FROM agent_tasks ORDER BY updated_at DESC"
            ).fetchall()
        return [
            {
                "task_id": row["task_id"],
                "workspace_root": row["workspace_root"],
                "status": row["status"],
                "state": row["state_json"],
            }
            for row in rows
        ]


class PostgresCodeIndexService(CodeIndexService):
    def __init__(self, workspace_service: WorkspaceService, database: PostgresDatabase):
        self.workspace_service = workspace_service
        self.database = database

    def status(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT * FROM code_indexes WHERE workspace_key = %s", (key,)
            ).fetchone()
        if row is None:
            return {
                "status": "not_indexed",
                "workspace_root": str(root),
                "indexed_at": None,
                "file_count": 0,
                "symbol_count": 0,
                "chunk_count": 0,
                "error": None,
            }
        return {
            "status": row["status"],
            "workspace_root": row["workspace_root"],
            "indexed_at": row["indexed_at"].isoformat() if row["indexed_at"] else None,
            "file_count": row["file_count"],
            "symbol_count": row["symbol_count"],
            "chunk_count": row["chunk_count"],
            "error": row["error"],
        }

    def refresh(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        self._set_status(key, str(root), "indexing")
        try:
            desired: dict[str, tuple[str, int, float, str]] = {}
            for item in self.workspace_service.list_files(workspace_id):
                if item.kind != "file":
                    continue
                path = root / item.path
                try:
                    content = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                desired[item.path] = (_content_hash(content), len(content.encode("utf-8")), path.stat().st_mtime, content)
            with self.database.connection() as connection:
                existing = {
                    row["path"]: row["content_hash"]
                    for row in connection.execute(
                        "SELECT path, content_hash FROM code_files WHERE workspace_key = %s", (key,)
                    ).fetchall()
                }
                for path in set(existing) - set(desired):
                    self._delete_file(connection, key, path)
                for path, (content_hash, size, modified_at, content) in desired.items():
                    if existing.get(path) == content_hash:
                        continue
                    self._delete_file(connection, key, path)
                    connection.execute(
                        """
                        INSERT INTO code_files (
                            workspace_key, path, language, content_hash, size_bytes, modified_at, indexed_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (key, path, self._language(path), content_hash, size, modified_at, _now()),
                    )
                    self._insert_file(connection, key, path, content)
                self._update_counts(connection, key)
            return self.status(workspace_id)
        except Exception as exc:
            self._set_status(key, str(root), "error", str(exc))
            raise CodeIndexError("Workspace indexing failed", code="index_failed") from exc

    def refresh_file(self, workspace_id: str, path: str) -> None:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        absolute = self.workspace_service.safe_path(workspace_id, path)
        if not absolute.is_file() or self.workspace_service._is_sensitive(absolute):
            self.remove_path(workspace_id, path)
            return
        try:
            content = absolute.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            self.remove_path(workspace_id, path)
            return
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT content_hash FROM code_files WHERE workspace_key = %s AND path = %s",
                (key, path),
            ).fetchone()
            content_hash = _content_hash(content)
            if row and row["content_hash"] == content_hash:
                return
            self._delete_file(connection, key, path)
            connection.execute(
                """
                INSERT INTO code_files (
                    workspace_key, path, language, content_hash, size_bytes, modified_at, indexed_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (key, path, self._language(path), content_hash, len(content.encode("utf-8")), absolute.stat().st_mtime, _now()),
            )
            self._insert_file(connection, key, path, content)
            self._update_counts(connection, key)

    def remove_path(self, workspace_id: str, path: str) -> None:
        key = _workspace_key(self.workspace_service.root_for(workspace_id).resolve())
        normalized = path.replace("\\", "/").rstrip("/")
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT path FROM code_files WHERE workspace_key = %s AND (path = %s OR path LIKE %s)",
                (key, normalized, f"{normalized}/%"),
            ).fetchall()
            for row in rows:
                self._delete_file(connection, key, row["path"])
            self._update_counts(connection, key)

    def search(self, workspace_id: str, query: str, *, limit: int = 100) -> list[SearchResult]:
        key = _workspace_key(self.workspace_service.root_for(workspace_id).resolve())
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT path, content,
                       ts_rank(search_vector, plainto_tsquery('simple', %s)) AS rank
                FROM code_chunks
                WHERE workspace_key = %s
                  AND search_vector @@ plainto_tsquery('simple', %s)
                ORDER BY rank DESC LIMIT %s
                """,
                (query, key, query, limit),
            ).fetchall()
        return [self._search_result(row) for row in rows]

    def symbols(self, workspace_id: str, query: str = "", *, limit: int = 100) -> list[dict[str, Any]]:
        key = _workspace_key(self.workspace_service.root_for(workspace_id).resolve())
        with self.database.connection() as connection:
            if query:
                rows = connection.execute(
                    """
                    SELECT path, name, kind, line_number AS line, column_number AS column,
                           signature, container
                    FROM code_symbols
                    WHERE workspace_key = %s AND name ILIKE %s
                    ORDER BY name, path, line_number LIMIT %s
                    """,
                    (key, f"%{query}%", limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT path, name, kind, line_number AS line, column_number AS column,
                           signature, container
                    FROM code_symbols
                    WHERE workspace_key = %s
                    ORDER BY path, line_number LIMIT %s
                    """,
                    (key, limit),
                ).fetchall()
        return rows

    def context_chunks(self, workspace_id: str, query: str, *, limit: int = 8,
                       signals: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        key = _workspace_key(self.workspace_service.root_for(workspace_id).resolve())
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT path, line_start, line_end, content,
                       ts_rank(search_vector, plainto_tsquery('simple', %s)) AS rank
                FROM code_chunks
                WHERE workspace_key = %s
                  AND search_vector @@ plainto_tsquery('simple', %s)
                ORDER BY rank DESC LIMIT %s
                """,
                (query, key, query, limit),
            ).fetchall()
        return [
            {
                "path": row["path"],
                "line_start": row["line_start"],
                "line_end": row["line_end"],
                "content": redact_secrets(row["content"]),
                "score": float(row.get("rank", 0) or 0),
                "reasons": ["lexical match"],
            }
            for row in rows
        ]

    def _set_status(self, key: str, root: str, status: str, error: str | None = None) -> None:
        with self.database.connection() as connection:
            connection.execute(
                """
                INSERT INTO code_indexes (workspace_key, workspace_root, status, error)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT(workspace_key) DO UPDATE SET
                    workspace_root = EXCLUDED.workspace_root,
                    status = EXCLUDED.status,
                    error = EXCLUDED.error
                """,
                (key, root, status, error),
            )

    def _update_counts(self, connection: Any, key: str) -> None:
        counts = connection.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM code_files WHERE workspace_key = %s) AS files,
                (SELECT COUNT(*) FROM code_symbols WHERE workspace_key = %s) AS symbols,
                (SELECT COUNT(*) FROM code_chunks WHERE workspace_key = %s) AS chunks
            """,
            (key, key, key),
        ).fetchone()
        connection.execute(
            """
            UPDATE code_indexes
            SET status = 'ready', error = NULL, indexed_at = %s,
                file_count = %s, symbol_count = %s, chunk_count = %s
            WHERE workspace_key = %s
            """,
            (_now(), counts["files"], counts["symbols"], counts["chunks"], key),
        )

    def _delete_file(self, connection: Any, key: str, path: str) -> None:
        connection.execute(
            "DELETE FROM code_files WHERE workspace_key = %s AND path = %s", (key, path)
        )

    def _insert_file(self, connection: Any, key: str, path: str, content: str) -> None:
        for symbol in self._symbols(path, content):
            connection.execute(
                """
                INSERT INTO code_symbols (
                    workspace_key, path, name, kind, line_number, column_number, signature, container
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    key,
                    path,
                    symbol["name"],
                    symbol["kind"],
                    symbol["line"],
                    symbol["column"],
                    symbol["signature"],
                    symbol["container"],
                ),
            )
        lines = content.splitlines()
        start = 0
        while start < len(lines):
            end = min(len(lines), start + self.CHUNK_LINES)
            chunk = "\n".join(lines[start:end])
            connection.execute(
                """
                INSERT INTO code_chunks (
                    workspace_key, path, line_start, line_end, content_hash, content, search_vector
                ) VALUES (%s, %s, %s, %s, %s, %s, to_tsvector('simple', %s))
                """,
                (key, path, start + 1, end, _content_hash(chunk), chunk, chunk),
            )
            if end == len(lines):
                break
            start = end - self.CHUNK_OVERLAP

    @staticmethod
    def _search_result(row: dict[str, Any]) -> SearchResult:
        lines = row["content"].splitlines()
        return SearchResult(path=row["path"], line=1, preview=lines[0][:500] if lines else "")


class PostgresCheckpointService:
    def __init__(self, workspace_service: WorkspaceService, database: PostgresDatabase):
        self.workspace_service = workspace_service
        self.database = database

    def _load(self, checkpoint_id: str) -> Checkpoint:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT * FROM checkpoints WHERE checkpoint_id = %s", (checkpoint_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("Unknown checkpoint", code="unknown_checkpoint")
            files = connection.execute(
                "SELECT * FROM checkpoint_files WHERE checkpoint_id = %s ORDER BY path",
                (checkpoint_id,),
            ).fetchall()
        return Checkpoint(
            checkpoint_id=row["checkpoint_id"],
            workspace_id=row["workspace_id"],
            files=[CheckpointFile(**item) for item in files],
            task_id=row["task_id"],
            workspace_root=row["workspace_root"],
        )

    def create(self, workspace_id: str, changes: list[ProposedChange], *, task_id: str | None = None) -> Checkpoint:
        checkpoint_id = uuid.uuid4().hex
        files = self._snapshot(workspace_id, changes)
        self._insert(checkpoint_id, workspace_id, task_id, files)
        return Checkpoint(checkpoint_id, workspace_id, files, task_id, str(self.workspace_service.root_for(workspace_id)))

    def apply(
        self,
        workspace_id: str,
        changes: list[ProposedChange],
        *,
        checkpoint_id: str | None = None,
        task_id: str | None = None,
    ) -> Checkpoint:
        checkpoint = None
        if checkpoint_id:
            checkpoint = self._load(checkpoint_id)
            if checkpoint.workspace_id != workspace_id:
                raise WorkspaceError("Checkpoint does not belong to this workspace", code="workspace_mismatch")
            existing_paths = {item.path for item in checkpoint.files}
            if any(change.path in existing_paths for change in changes):
                raise WorkspaceError("This change was already approved", code="duplicate_approval")
        snapshots = self._snapshot(workspace_id, changes)
        try:
            for change in changes:
                if change.change_type == "create":
                    self.workspace_service.create_file(workspace_id, change.path, change.proposed_content)
                else:
                    self.workspace_service.save_file(workspace_id, change.path, change.proposed_content)
        except Exception as exc:
            self._rollback(workspace_id, snapshots)
            if isinstance(exc, WorkspaceError):
                raise
            raise WorkspaceError("AI changes could not be applied; attempted writes were rolled back", code="apply_failed") from exc
        checkpoint_id = checkpoint_id or uuid.uuid4().hex
        if checkpoint_id and checkpoint:
            self._append(checkpoint_id, snapshots)
            checkpoint.files.extend(snapshots)
            return checkpoint
        self._insert(checkpoint_id, workspace_id, task_id, snapshots)
        return Checkpoint(checkpoint_id, workspace_id, snapshots, task_id, str(self.workspace_service.root_for(workspace_id)))

    def _snapshot(self, workspace_id: str, changes: list[ProposedChange]) -> list[CheckpointFile]:
        snapshots: list[CheckpointFile] = []
        for change in changes:
            path = self.workspace_service.safe_path(workspace_id, change.path)
            current = None
            if path.exists():
                try:
                    current = path.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    raise WorkspaceError(f"Cannot modify binary file: {change.path}", code="binary_file") from exc
            if change.change_type == "modify" and (current is None or content_hash(current) != change.original_hash):
                raise WorkspaceError(f"File changed since the proposal was generated: {change.path}", code="stale_change")
            if change.change_type == "create" and path.exists():
                raise WorkspaceError(f"File already exists: {change.path}", code="stale_change")
            snapshots.append(
                CheckpointFile(
                    path=change.path,
                    original_content=current,
                    applied_content=change.proposed_content,
                    original_hash=content_hash(current) if current is not None else None,
                    applied_hash=content_hash(change.proposed_content),
                )
            )
        return snapshots

    def _insert(self, checkpoint_id: str, workspace_id: str, task_id: str | None, files: list[CheckpointFile]) -> None:
        with self.database.connection() as connection:
            connection.execute(
                """
                INSERT INTO checkpoints (checkpoint_id, workspace_id, task_id, workspace_root, created_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (checkpoint_id, workspace_id, task_id, str(self.workspace_service.root_for(workspace_id)), _now()),
            )
            self._append(checkpoint_id, files, connection)

    def _append(self, checkpoint_id: str, files: list[CheckpointFile], connection: Any | None = None) -> None:
        if connection is None:
            with self.database.connection() as active:
                self._append(checkpoint_id, files, active)
            return
        for item in files:
            connection.execute(
                """
                INSERT INTO checkpoint_files (
                    checkpoint_id, path, original_content, applied_content, original_hash, applied_hash
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    checkpoint_id,
                    item.path,
                    item.original_content,
                    item.applied_content,
                    item.original_hash,
                    item.applied_hash,
                ),
            )

    def _rollback(self, workspace_id: str, snapshots: list[CheckpointFile]) -> None:
        for item in reversed(snapshots):
            path = self.workspace_service.safe_path(workspace_id, item.path)
            if item.original_content is None:
                if path.exists() and path.is_file():
                    path.unlink()
            else:
                self.workspace_service.save_file(workspace_id, item.path, item.original_content)

    def undo(self, checkpoint_id: str) -> None:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT restored FROM checkpoints WHERE checkpoint_id = %s", (checkpoint_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("Unknown checkpoint", code="unknown_checkpoint")
            if row["restored"]:
                raise WorkspaceError("This AI checkpoint has already been restored", code="checkpoint_already_restored")
        checkpoint = self._load(checkpoint_id)
        try:
            self.workspace_service.root_for(checkpoint.workspace_id)
        except WorkspaceError:
            if not checkpoint.workspace_root:
                raise WorkspaceError("Checkpoint workspace is no longer available", code="unknown_workspace")
            checkpoint.workspace_id, _ = self.workspace_service.open_workspace(checkpoint.workspace_root)
        for item in checkpoint.files:
            path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
            current = path.read_text(encoding="utf-8") if path.exists() and path.is_file() else None
            if current is None or content_hash(current) != item.applied_hash:
                raise WorkspaceError(f"Cannot undo because the file changed after AI approval: {item.path}", code="restore_conflict")
        for item in checkpoint.files:
            path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
            if item.original_content is None:
                path.unlink()
            else:
                self.workspace_service.save_file(checkpoint.workspace_id, item.path, item.original_content)
        with self.database.connection() as connection:
            connection.execute(
                "UPDATE checkpoints SET restored = TRUE WHERE checkpoint_id = %s", (checkpoint_id,)
            )


class PostgresHistoryService:
    def __init__(self, workspace_service: WorkspaceService, database: PostgresDatabase):
        self.workspace_service = workspace_service
        self.database = database

    def _key(self, workspace_id: str) -> str:
        return _workspace_key(self.workspace_service.root_for(workspace_id).resolve())

    def record(self, workspace_id: str, relative_path: str, content: str) -> dict[str, Any]:
        path = self.workspace_service.safe_path(workspace_id, relative_path)
        if self.workspace_service._is_sensitive(path):
            raise WorkspaceError("Sensitive files cannot be stored in history", code="sensitive_file")
        key = self._key(workspace_id)
        normalized = relative_path.replace("\\", "/")
        record = {
            "version_id": uuid.uuid4().hex,
            "path": normalized,
            "hash": _content_hash(content),
            "created_at": _now().isoformat(),
        }
        with self.database.connection() as connection:
            connection.execute(
                """
                INSERT INTO history_records (
                    version_id, workspace_key, path, content, content_hash, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (record["version_id"], key, normalized, content, record["hash"], record["created_at"]),
            )
            connection.execute(
                """
                DELETE FROM history_records
                WHERE workspace_key = %s AND path = %s AND version_id <> %s
                  AND version_id NOT IN (
                      SELECT version_id FROM history_records
                      WHERE workspace_key = %s AND path = %s
                      ORDER BY created_at DESC LIMIT 200
                  )
                """,
                (key, normalized, record["version_id"], key, normalized),
            )
        return record

    def list(self, workspace_id: str, relative_path: str | None = None) -> list[dict[str, Any]]:
        key = self._key(workspace_id)
        with self.database.connection() as connection:
            if relative_path:
                rows = connection.execute(
                    """
                    SELECT version_id, path, content_hash AS hash, created_at
                    FROM history_records WHERE workspace_key = %s AND path = %s
                    ORDER BY created_at DESC
                    """,
                    (key, relative_path.replace("\\", "/")),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT version_id, path, content_hash AS hash, created_at
                    FROM history_records WHERE workspace_key = %s ORDER BY created_at DESC
                    """,
                    (key,),
                ).fetchall()
        return [
            {
                "version_id": row["version_id"],
                "path": row["path"],
                "hash": row["hash"],
                "created_at": row["created_at"].isoformat(),
            }
            for row in rows
        ]

    def restore(self, workspace_id: str, version_id: str) -> dict[str, Any]:
        key = self._key(workspace_id)
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT * FROM history_records WHERE workspace_key = %s AND version_id = %s",
                (key, version_id),
            ).fetchone()
        if row is None:
            raise WorkspaceError("History version was not found", code="history_not_found")
        self.workspace_service.save_file(workspace_id, row["path"], row["content"])
        return {
            "version_id": row["version_id"],
            "path": row["path"],
            "hash": row["content_hash"],
            "created_at": row["created_at"].isoformat(),
        }


class PostgresDiagnosticsService:
    def __init__(self, database: PostgresDatabase):
        self.database = database

    @staticmethod
    def redact(value: str) -> str:
        return redact_secrets(value, replacement="<redacted>")

    def log(self, level: str, message: str) -> None:
        with self.database.connection() as connection:
            connection.execute(
                "INSERT INTO diagnostics (created_at, level, message) VALUES (%s, %s, %s)",
                (_now(), level, self.redact(message)),
            )

    def recent(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT created_at, level, message FROM diagnostics
                ORDER BY created_at DESC LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return [
            {"created_at": row["created_at"].isoformat(), "level": row["level"], "message": row["message"]}
            for row in rows
        ]
