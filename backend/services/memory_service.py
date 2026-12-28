"""Persistent, approval-gated project memory for Mantis."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from backend.agents.development.schemas import MemoryProposal, MemoryProposalRequest
from backend.core.security import redact_secrets

from .workspace_service import WorkspaceError, WorkspaceService

MAX_MEMORY_CONTEXT_CHARS = 8_000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize(value: str) -> str:
    return " ".join(value.strip().lower().split())


class MemoryError(Exception):
    def __init__(self, message: str, *, code: str):
        super().__init__(message)
        self.code = code


class MemoryService:
    def __init__(self, workspace_service: WorkspaceService, db_path: str | Path | None = None):
        if db_path is None:
            data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis"
            db_path = data_dir / "memory.sqlite3"
        self.db_path = Path(db_path)
        # No shared probe file and no silent switch to another location.
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.workspace_service = workspace_service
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
                CREATE TABLE IF NOT EXISTS memory_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    workspace_key TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    fact TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    existing_fact TEXT,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS memory_proposals_workspace ON memory_proposals(workspace_key, status)"
            )

    def _workspace_key(self, workspace_id: str) -> tuple[str, Path]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = hashlib.sha256(str(root).casefold().encode("utf-8")).hexdigest()
        return key, root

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

    def relevant_entries(
        self,
        workspace_id: str,
        query: str,
        *,
        limit: int = 6,
        max_chars: int = 4_000,
        explicit: bool = False,
    ) -> list[str]:
        """Return bounded, lexically relevant facts from approved project memory."""
        _, entries = self.read(workspace_id)
        if explicit:
            selected = entries[-max(1, limit):]
        else:
            tokens = [token for token in re.findall(r"[A-Za-z0-9_./-]+", query.casefold()) if len(token) > 1]
            query_text = query.casefold()
            scored: list[tuple[int, int, str]] = []
            for index, entry in enumerate(entries):
                value = entry.casefold()
                score = sum(4 for token in tokens if token in value)
                score += sum(2 for token in tokens if token.rsplit("/", 1)[-1] in value)
                if any(marker in query_text and marker in value for marker in ("react", "python", "fastapi", "typescript", "database", "postgres", "sqlite")):
                    score += 3
                if score:
                    scored.append((score, index, entry))
            selected = [entry for _, _, entry in sorted(scored, key=lambda item: (-item[0], -item[1]))[:max(1, limit)]]
        result: list[str] = []
        used = 0
        for entry in selected:
            if entry in result:
                continue
            remaining = max_chars - used
            if remaining <= 0:
                break
            clipped = entry[:remaining]
            result.append(clipped)
            used += len(clipped)
        return result

    def list_proposals(self, workspace_id: str, *, include_resolved: bool = False) -> list[MemoryProposal]:
        workspace_key, _ = self._workspace_key(workspace_id)
        query = "SELECT * FROM memory_proposals WHERE workspace_key = ?"
        parameters: tuple[Any, ...] = (workspace_key,)
        if not include_resolved:
            query += " AND status = 'pending'"
        query += " ORDER BY created_at DESC"
        with self._lock, self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._proposal_from_row(row) for row in rows]

    def propose(self, workspace_id: str, payload: MemoryProposalRequest) -> MemoryProposal:
        workspace_key, _ = self._workspace_key(workspace_id)
        fact = payload.fact.strip()
        reason = payload.reason.strip()
        existing_fact = payload.existing_fact.strip() if payload.existing_fact else None
        if redact_secrets(fact) != fact or redact_secrets(reason) != reason:
            raise MemoryError("Secrets cannot be stored in project memory", code="memory_secret")
        _, entries = self.read(workspace_id)
        normalized_entries = {_normalize(entry): entry for entry in entries}
        normalized_fact = _normalize(fact)
        if payload.action == "add":
            if normalized_fact in normalized_entries:
                raise MemoryError("This fact already exists in project memory", code="memory_duplicate")
        else:
            target = existing_fact or fact
            if _normalize(target) not in normalized_entries:
                raise MemoryError("The referenced project fact no longer exists", code="memory_fact_not_found")
            if payload.action == "update" and normalized_fact in normalized_entries and normalized_fact != _normalize(target):
                raise MemoryError("The proposed fact already exists in project memory", code="memory_duplicate")

        with self._lock, self._connect() as connection:
            existing = connection.execute(
                """
                SELECT * FROM memory_proposals
                WHERE workspace_key = ? AND status = 'pending'
                  AND action = ? AND fact = ? AND COALESCE(existing_fact, '') = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (workspace_key, payload.action, fact, existing_fact or ""),
            ).fetchone()
            if existing:
                raise MemoryError("This fact already has a pending memory proposal", code="memory_duplicate")
            proposal_id = uuid.uuid4().hex
            timestamp = _now()
            connection.execute(
                """
                INSERT INTO memory_proposals (
                    proposal_id, workspace_key, workspace_id, action, fact, reason,
                    existing_fact, status, created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, NULL)
                """,
                (
                    proposal_id,
                    workspace_key,
                    workspace_id,
                    payload.action,
                    fact,
                    reason,
                    existing_fact,
                    timestamp,
                ),
            )
            row = connection.execute("SELECT * FROM memory_proposals WHERE proposal_id = ?", (proposal_id,)).fetchone()
        return self._proposal_from_row(row)

    def approve(self, workspace_id: str, proposal_id: str) -> MemoryProposal:
        workspace_key, _ = self._workspace_key(workspace_id)
        with self._lock:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT * FROM memory_proposals WHERE proposal_id = ? AND workspace_key = ?",
                    (proposal_id, workspace_key),
                ).fetchone()
                if row is None:
                    raise MemoryError("Unknown memory proposal", code="memory_proposal_not_found")
                if row["status"] != "pending":
                    raise MemoryError("Memory proposal is no longer pending", code="memory_proposal_resolved")
                proposal = self._proposal_from_row(row)
                content, entries = self.read(workspace_id)
                updated = self._apply(content, entries, proposal)
                self._write(workspace_id, updated)
                connection.execute(
                    "UPDATE memory_proposals SET status = 'approved', resolved_at = ? WHERE proposal_id = ?",
                    (_now(), proposal_id),
                )
                resolved = connection.execute("SELECT * FROM memory_proposals WHERE proposal_id = ?", (proposal_id,)).fetchone()
        return self._proposal_from_row(resolved)

    def reject(self, workspace_id: str, proposal_id: str) -> MemoryProposal:
        workspace_key, _ = self._workspace_key(workspace_id)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM memory_proposals WHERE proposal_id = ? AND workspace_key = ?",
                (proposal_id, workspace_key),
            ).fetchone()
            if row is None:
                raise MemoryError("Unknown memory proposal", code="memory_proposal_not_found")
            if row["status"] != "pending":
                raise MemoryError("Memory proposal is no longer pending", code="memory_proposal_resolved")
            connection.execute(
                "UPDATE memory_proposals SET status = 'rejected', resolved_at = ? WHERE proposal_id = ?",
                (_now(), proposal_id),
            )
            resolved = connection.execute("SELECT * FROM memory_proposals WHERE proposal_id = ?", (proposal_id,)).fetchone()
        return self._proposal_from_row(resolved)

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
            "Extract only durable project facts that are explicitly supported by the task, answer, or context. "
            "Do not infer preferences, do not include secrets or credentials, and do not repeat existing memory. "
            "Return JSON with a proposals array. Each proposal has action ('add', 'update', or 'remove'), fact, "
            "reason, and existing_fact when updating/removing. Use no proposal when there is no verified durable fact."
        )
        try:
            response = await gateway.complete(
                [{"role": "system", "content": prompt},
                 {"role": "user", "content": f"Task:\n{task[:12000]}\nAnswer:\n{answer[:12000]}\nContext:\n{context[:12000]}"}],
                profile=profile, response_format={"type": "json_object"}, allow_fallback=True,
            )
            raw = response.structured_data
            if raw is None:
                raw = json.loads(response.content)
            candidates = raw.get("proposals", []) if isinstance(raw, dict) else []
        except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
            return [], f"Memory proposal extraction returned invalid data: {type(exc).__name__}"
        except Exception as exc:
            return [], f"Memory proposal extraction failed: {type(exc).__name__}"

        proposals: list[MemoryProposal] = []
        for candidate in candidates[:10]:
            try:
                payload = MemoryProposalRequest.model_validate(candidate)
                proposals.append(self.propose(workspace_id, payload))
            except (ValidationError, MemoryError):
                continue
        return proposals, None

    @staticmethod
    def _entries(content: str) -> list[str]:
        entries: list[str] = []
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith(("- ", "* ")):
                value = stripped[2:].strip()
                if value:
                    entries.append(value)
        return entries

    @staticmethod
    def _apply(content: str, entries: list[str], proposal: MemoryProposal) -> str:
        if proposal.action == "add":
            if not content.strip():
                return "# Project Memory\n\n- " + proposal.fact + "\n"
            separator = "" if content.endswith("\n") else "\n"
            return f"{content}{separator}- {proposal.fact}\n"

        target = proposal.existing_fact or proposal.fact
        lines = content.splitlines(keepends=True)
        for index, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith(("- ", "* ")) and _normalize(stripped[2:].strip()) == _normalize(target):
                if proposal.action == "remove":
                    del lines[index]
                else:
                    ending = "\n" if line.endswith("\n") else ""
                    lines[index] = f"- {proposal.fact}{ending}"
                return "".join(lines)
        raise MemoryError("The referenced project fact no longer exists", code="memory_fact_not_found")

    def _write(self, workspace_id: str, content: str) -> None:
        _, root = self._workspace_key(workspace_id)
        memory_path = root / ".mantis" / "memory.md"
        try:
            memory_path.parent.mkdir(parents=True, exist_ok=True)
            if memory_path.exists():
                self.workspace_service.save_file(workspace_id, ".mantis/memory.md", content)
            else:
                self.workspace_service.create_file(workspace_id, ".mantis/memory.md", content)
        except (OSError, WorkspaceError) as exc:
            raise MemoryError("Project memory could not be updated", code="memory_write_failed") from exc

    @staticmethod
    def _proposal_from_row(row: sqlite3.Row) -> MemoryProposal:
        return MemoryProposal(
            proposal_id=row["proposal_id"],
            workspace_key=row["workspace_key"],
            action=row["action"],
            fact=row["fact"],
            reason=row["reason"],
            existing_fact=row["existing_fact"],
            status=row["status"],
            created_at=datetime.fromisoformat(row["created_at"]),
            resolved_at=datetime.fromisoformat(row["resolved_at"]) if row["resolved_at"] else None,
        )
