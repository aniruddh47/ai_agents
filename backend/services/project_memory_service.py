"""Profile- and project-scoped notes used as bounded Mantis project memory."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from backend.core.security import redact_secrets


class ProjectMemoryService:
    MAX_CHARS = 20_000

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis"
            db_path = data_dir / "project-memory.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".memory-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "project-memory.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS project_memory (
                    profile_id TEXT NOT NULL,
                    workspace_key TEXT NOT NULL,
                    workspace_path TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (profile_id, workspace_key)
                )"""
            )
            connection.execute("""CREATE TABLE IF NOT EXISTS project_memory_sources (
                profile_id TEXT NOT NULL, workspace_key TEXT NOT NULL, entry_hash TEXT NOT NULL,
                path TEXT NOT NULL, content_hash TEXT NOT NULL,
                PRIMARY KEY(profile_id, workspace_key, entry_hash, path)
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS project_memory_profiles (
                profile_id TEXT NOT NULL, workspace_key TEXT NOT NULL, profile_content TEXT NOT NULL,
                content_hash TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(profile_id, workspace_key)
            )""")

    def get(self, profile_id: str | None, workspace_path: str | Path) -> dict[str, str]:
        profile, key, canonical = self._scope(profile_id, workspace_path)
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT content, updated_at FROM project_memory WHERE profile_id=? AND workspace_key=?", (profile, key)).fetchone()
        return {"content": row[0], "updated_at": row[1]} if row else {"content": "", "updated_at": ""}

    def sync_project_profile(self, profile_id: str | None, workspace_path: str | Path, content: str) -> dict[str, str]:
        profile, key, _ = self._scope(profile_id, workspace_path)
        safe_content = redact_secrets(content.strip())[:8_000]
        digest = hashlib.sha256(safe_content.encode("utf-8")).hexdigest()
        updated = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO project_memory_profiles VALUES (?,?,?,?,?) ON CONFLICT(profile_id,workspace_key) DO UPDATE SET profile_content=excluded.profile_content,content_hash=excluded.content_hash,updated_at=CASE WHEN project_memory_profiles.content_hash != excluded.content_hash THEN excluded.updated_at ELSE project_memory_profiles.updated_at END",
                (profile, key, safe_content, digest, updated),
            )
            row = connection.execute("SELECT profile_content,updated_at FROM project_memory_profiles WHERE profile_id=? AND workspace_key=?", (profile, key)).fetchone()
        return {"content": row[0], "updated_at": row[1]}

    def get_project_profile(self, profile_id: str | None, workspace_path: str | Path) -> dict[str, str]:
        profile, key, _ = self._scope(profile_id, workspace_path)
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT profile_content,updated_at FROM project_memory_profiles WHERE profile_id=? AND workspace_key=?", (profile, key)).fetchone()
        return {"content": row[0], "updated_at": row[1]} if row else {"content": "", "updated_at": ""}

    def set(self, profile_id: str | None, workspace_path: str | Path, content: str) -> dict[str, str]:
        if not isinstance(content, str) or len(content) > self.MAX_CHARS:
            raise ValueError(f"Project memory must be at most {self.MAX_CHARS} characters")
        profile, key, canonical = self._scope(profile_id, workspace_path)
        safe_content = redact_secrets(content.strip())
        updated = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO project_memory (profile_id,workspace_key,workspace_path,content,updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(profile_id,workspace_key) DO UPDATE SET workspace_path=excluded.workspace_path,content=excluded.content,updated_at=excluded.updated_at",
                (profile, key, canonical, safe_content, updated),
            )
            connection.execute("DELETE FROM project_memory_sources WHERE profile_id=? AND workspace_key=?", (profile, key))
        return {"content": safe_content, "updated_at": updated}

    def append(self, profile_id: str | None, workspace_path: str | Path, entry: str, *, source_hashes: dict[str, str] | None = None) -> dict[str, str]:
        current = self.get(profile_id, workspace_path)["content"]
        addition = redact_secrets(entry.strip())
        if not addition:
            return self.get(profile_id, workspace_path)
        profile, key, _ = self._scope(profile_id, workspace_path)
        with self._lock, self._connect() as connection:
            retained_sources = connection.execute(
                "SELECT entry_hash,path,content_hash FROM project_memory_sources WHERE profile_id=? AND workspace_key=?",
                (profile, key),
            ).fetchall()
        combined = f"{current}\n\n{addition}".strip()
        if len(combined) > self.MAX_CHARS:
            combined = combined[-self.MAX_CHARS :]
        result = self.set(profile_id, workspace_path, combined)
        if retained_sources or source_hashes:
            with self._lock, self._connect() as connection:
                connection.executemany("INSERT OR REPLACE INTO project_memory_sources(profile_id,workspace_key,entry_hash,path,content_hash) VALUES (?,?,?,?,?)", [
                    (profile, key, row["entry_hash"], row["path"], row["content_hash"]) for row in retained_sources
                ])
                digest = hashlib.sha256(addition.encode("utf-8")).hexdigest()
                connection.executemany(
                    "INSERT OR REPLACE INTO project_memory_sources(profile_id,workspace_key,entry_hash,path,content_hash) VALUES (?,?,?,?,?)",
                    [(profile, key, digest, path.replace("\\", "/"), value) for path, value in (source_hashes or {}).items()],
                )
        return result

    def retrieve(self, profile_id: str | None, workspace_path: str | Path, query: str, *, max_chars: int = 4_000) -> dict[str, str]:
        """Return only keyword-relevant entries; auto notes are omitted when source files changed."""
        profile, key, _ = self._scope(profile_id, workspace_path)
        record = self.get(profile_id, workspace_path)
        terms = {word.casefold() for word in re.findall(r"[A-Za-z0-9_+#.-]{3,}", query)}
        paragraphs = [item.strip() for item in re.split(r"\n\s*\n", record["content"]) if item.strip()]
        with self._lock, self._connect() as connection:
            source_rows = connection.execute("SELECT entry_hash,path,content_hash FROM project_memory_sources WHERE profile_id=? AND workspace_key=?", (profile, key)).fetchall()
        sources_by_entry: dict[str, list[sqlite3.Row]] = {}
        for source in source_rows:
            sources_by_entry.setdefault(source["entry_hash"], []).append(source)
        ranked: list[tuple[int, int, str]] = []
        for index, paragraph in enumerate(paragraphs):
            digest = hashlib.sha256(paragraph.encode("utf-8")).hexdigest()
            sources = sources_by_entry.get(digest, [])
            if sources and any(self._current_hash(Path(workspace_path) / row["path"]) != row["content_hash"] for row in sources):
                continue
            body_terms = {word.casefold() for word in re.findall(r"[A-Za-z0-9_+#.-]{3,}", paragraph)}
            score = len(terms & body_terms)
            if score:
                ranked.append((score, index, paragraph))
        ranked.sort(key=lambda item: (-item[0], -item[1]))
        chosen: list[str] = []
        used = 0
        for _, _, paragraph in ranked:
            if len(paragraph) + used > max(0, max_chars):
                continue
            chosen.append(paragraph)
            used += len(paragraph) + 2
        return {"content": "\n\n".join(chosen), "updated_at": record["updated_at"]}

    @staticmethod
    def _current_hash(path: Path) -> str | None:
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None

    @staticmethod
    def _scope(profile_id: str | None, workspace_path: str | Path) -> tuple[str, str, str]:
        profile = (profile_id or "local-default").strip()[:128] or "local-default"
        canonical = str(Path(workspace_path).expanduser().resolve())
        normalized = canonical.casefold() if os.name == "nt" else canonical
        key = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return profile, key, canonical

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection
