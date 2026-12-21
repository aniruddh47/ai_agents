"""Bounded, workspace-scoped persistence for encrypted Edit Mode proposals."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.agents.development.schemas import ChangeSet
from backend.services.protected_storage import protect, unprotect


def workspace_identity(root: str | Path) -> str:
    canonical = os.path.normcase(str(Path(root).expanduser().resolve(strict=True)))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ProposalCapacityError(RuntimeError):
    pass


class EditProposalStore:
    """Metadata is queryable in SQLite; source-bearing proposal JSON is DPAPI-encrypted."""

    def __init__(self, path: str | Path, *, max_proposals: int = 500, pending_ttl_days: int = 30, retention_days: int = 90):
        self.path = str(path)
        self.max_proposals = max_proposals
        self.pending_ttl_days = pending_ttl_days
        self.retention_days = retention_days
        self._lock = threading.RLock()
        self._memory_connection = sqlite3.connect(":memory:", check_same_thread=False) if self.path == ":memory:" else None
        if self._memory_connection is not None:
            self._memory_connection.row_factory = sqlite3.Row
        if self.path != ":memory:":
            target = Path(self.path)
            target.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS edit_proposals (
                    task_id TEXT PRIMARY KEY,
                    proposal_id TEXT NOT NULL,
                    workspace_identity TEXT NOT NULL,
                    conversation_id TEXT,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    protected_payload BLOB NOT NULL
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS idx_edit_proposals_scope ON edit_proposals(workspace_identity, conversation_id, updated_at)")

    def _connect(self) -> sqlite3.Connection:
        connection = self._memory_connection or sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def _prune(self, connection: sqlite3.Connection, now: datetime) -> None:
        terminal_before = (now - timedelta(days=self.retention_days)).isoformat()
        connection.execute(
            "DELETE FROM edit_proposals WHERE updated_at < ? AND status IN ('applied','rejected','conflict','undone')",
            (terminal_before,),
        )

    def save(self, proposal: ChangeSet, workspace_root: str | Path) -> None:
        now = datetime.now(timezone.utc)
        payload = protect(proposal.model_dump_json().encode("utf-8"))
        identity = workspace_identity(workspace_root)
        with self._lock, self._connect() as connection:
            self._prune(connection, now)
            exists = connection.execute("SELECT workspace_identity FROM edit_proposals WHERE task_id = ?", (proposal.task_id,)).fetchone()
            if exists is not None and exists["workspace_identity"] != identity:
                raise ProposalCapacityError("Request ID is already bound to a different workspace.")
            if exists is None:
                count = connection.execute("SELECT COUNT(*) FROM edit_proposals").fetchone()[0]
                if count >= self.max_proposals:
                    raise ProposalCapacityError("Edit proposal storage is full; remove older completed proposals before creating more.")
            connection.execute(
                """INSERT INTO edit_proposals
                   (task_id, proposal_id, workspace_identity, conversation_id, status, created_at, updated_at, protected_payload)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(task_id) DO UPDATE SET proposal_id=excluded.proposal_id,
                   workspace_identity=excluded.workspace_identity, conversation_id=excluded.conversation_id,
                   status=excluded.status, updated_at=excluded.updated_at, protected_payload=excluded.protected_payload""",
                (proposal.task_id, proposal.change_set_id, identity, proposal.conversation_id, proposal.status,
                 proposal.created_at.isoformat(), now.isoformat(), payload),
            )

    def contains_task(self, task_id: str) -> bool:
        with self._lock, self._connect() as connection:
            return connection.execute("SELECT 1 FROM edit_proposals WHERE task_id = ?", (task_id,)).fetchone() is not None

    def load_for_workspace(self, workspace_id: str, workspace_root: str | Path, conversation_id: str) -> list[ChangeSet]:
        identity = workspace_identity(workspace_root)
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM edit_proposals WHERE workspace_identity = ? AND conversation_id = ? ORDER BY created_at",
                (identity, conversation_id),
            ).fetchall()
        proposals: list[ChangeSet] = []
        now = datetime.now(timezone.utc)
        for row in rows:
            proposal = ChangeSet.model_validate_json(unprotect(bytes(row["protected_payload"])).decode("utf-8"))
            if proposal.change_set_id != row["proposal_id"] or proposal.task_id != row["task_id"]:
                continue
            proposal.workspace_id = workspace_id
            if proposal.status == "pending" and now - proposal.created_at > timedelta(days=self.pending_ttl_days):
                proposal.status = "conflict"
                for change in proposal.changes:
                    if change.status == "pending":
                        change.status = "conflict"
                        change.validation_errors.append("This restored proposal expired; generate and review a fresh proposal.")
                        change.validation_status = "invalid"
            proposals.append(proposal)
        return proposals

    def load_task_for_workspace(self, task_id: str, workspace_id: str, workspace_root: str | Path) -> ChangeSet | None:
        identity = workspace_identity(workspace_root)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM edit_proposals WHERE task_id = ? AND workspace_identity = ?",
                (task_id, identity),
            ).fetchone()
        if row is None:
            return None
        proposal = ChangeSet.model_validate_json(unprotect(bytes(row["protected_payload"])).decode("utf-8"))
        if proposal.change_set_id != row["proposal_id"] or proposal.task_id != task_id:
            return None
        proposal.workspace_id = workspace_id
        if proposal.status == "pending" and datetime.now(timezone.utc) - proposal.created_at > timedelta(days=self.pending_ttl_days):
            proposal.status = "conflict"
            for change in proposal.changes:
                if change.status == "pending":
                    change.status = "conflict"
                    change.validation_errors.append("This restored proposal expired; generate and review a fresh proposal.")
                    change.validation_status = "invalid"
        return proposal

    def delete(self, task_id: str, workspace_root: str | Path) -> bool:
        identity = workspace_identity(workspace_root)
        with self._lock, self._connect() as connection:
            cursor = connection.execute("DELETE FROM edit_proposals WHERE task_id = ? AND workspace_identity = ?", (task_id, identity))
            return cursor.rowcount > 0

