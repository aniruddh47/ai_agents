"""Workspace-scoped code indexing with a safe local SQLite fallback.

The index is derived cache data. WorkspaceService remains the authority for
authorization, ignore rules, sensitive files, symlinks and size limits.
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
import sqlite3
import tempfile
import threading
import time
from typing import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.agents.development.schemas import SearchResult
from backend.core.security import redact_secrets
from backend.services.workspace_service import WorkspaceError, WorkspaceService


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _workspace_key(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).casefold().encode("utf-8")).hexdigest()


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _language(path: str) -> str:
    return {
        ".py": "python", ".js": "javascript", ".jsx": "javascript",
        ".ts": "typescript", ".tsx": "typescript", ".java": "java",
        ".go": "go", ".rs": "rust", ".json": "json", ".md": "markdown",
        ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".css": "css",
        ".html": "html",
    }.get(Path(path).suffix.lower(), Path(path).suffix.lower().lstrip(".") or "text")


class CodeIndexError(Exception):
    def __init__(self, message: str, *, code: str = "code_index_error") -> None:
        super().__init__(message)
        self.code = code


class CodeIndexService:
    """Incremental symbol/chunk index shared by API, context and agent search."""

    CHUNK_LINES = 80
    CHUNK_OVERLAP = 10

    def __init__(self, workspace_service: WorkspaceService, db_path: str | Path | None = None):
        if db_path is None:
            db_path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "code-index.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".mantis-index-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except (OSError, PermissionError):
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "code-index.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.workspace_service = workspace_service
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS code_index_workspaces (
                    workspace_key TEXT PRIMARY KEY,
                    workspace_root TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    indexed_at TEXT,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    symbol_count INTEGER NOT NULL DEFAULT 0,
                    chunk_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS code_index_files (
                    workspace_key TEXT NOT NULL,
                    path TEXT NOT NULL,
                    language TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    indexed_at TEXT NOT NULL,
                    PRIMARY KEY (workspace_key, path)
                );
                CREATE TABLE IF NOT EXISTS code_index_symbols (
                    workspace_key TEXT NOT NULL,
                    path TEXT NOT NULL,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    line INTEGER NOT NULL,
                    column_number INTEGER NOT NULL,
                    signature TEXT NOT NULL,
                    container TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS code_index_symbols_lookup
                    ON code_index_symbols(workspace_key, name, kind);
                CREATE TABLE IF NOT EXISTS code_index_chunks (
                    workspace_key TEXT NOT NULL,
                    path TEXT NOT NULL,
                    line_start INTEGER NOT NULL,
                    line_end INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    content TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS code_index_fts USING fts5(
                    workspace_key UNINDEXED, path UNINDEXED, content
                );
                """
            )

    def status(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM code_index_workspaces WHERE workspace_key = ?", (key,)
            ).fetchone()
        if row is None:
            return {"status": "not_indexed", "workspace_root": str(root), "indexed_at": None,
                    "file_count": 0, "symbol_count": 0, "chunk_count": 0, "error": None}
        return {"status": row["status"], "workspace_root": row["workspace_root"],
                "indexed_at": row["indexed_at"], "file_count": row["file_count"],
                "symbol_count": row["symbol_count"], "chunk_count": row["chunk_count"],
                "error": row["error"]}

    def refresh(
        self,
        workspace_id: str,
        *,
        cancel_check: Callable[[], bool] | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        max_files: int | None = 10_000,
        max_duration_seconds: float | None = 120.0,
        max_total_bytes: int | None = 100_000_000,
    ) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        started = time.monotonic()
        self._set_status(key, str(root), "indexing")
        try:
            discovered, traversal = self.workspace_service.list_files_with_metadata(
                workspace_id,
                max_files=max_files,
                max_duration_seconds=max_duration_seconds,
                max_total_bytes=max_total_bytes,
                cancel_check=cancel_check,
            )
            if progress_callback:
                progress_callback({"stage": "discovered", **traversal})
            if cancel_check and cancel_check():
                self._set_status(key, str(root), "cancelled")
                return self.status(workspace_id)
            allowed = {
                item.path for item in discovered
                if item.kind == "file" and self._is_indexable_path(item.path)
            }
            desired: dict[str, tuple[str, int, str]] = {}
            for relative in sorted(allowed):
                if cancel_check and cancel_check():
                    self._set_status(key, str(root), "cancelled")
                    return self.status(workspace_id)
                if max_duration_seconds is not None and time.monotonic() - started >= max_duration_seconds:
                    traversal["complete"] = False
                    break
                try:
                    content, size = self.workspace_service.read_file(workspace_id, relative)
                except (WorkspaceError, OSError):
                    continue
                desired[relative] = (_content_hash(content), size, content)
                if progress_callback:
                    progress_callback({"stage": "indexing", "files_processed": len(desired), "total_files": len(allowed), **traversal})
            with self._lock, self._connect() as connection:
                existing = {
                    row["path"]: row["content_hash"]
                    for row in connection.execute(
                        "SELECT path, content_hash FROM code_index_files WHERE workspace_key = ?", (key,)
                    )
                }
                for relative, (digest, size, content) in desired.items():
                    if cancel_check and cancel_check():
                        self._set_status(key, str(root), "cancelled")
                        return self.status(workspace_id)
                    if max_duration_seconds is not None and time.monotonic() - started >= max_duration_seconds:
                        traversal["complete"] = False
                        break
                    if existing.get(relative) == digest:
                        continue
                    self._delete_file(connection, key, relative)
                    connection.execute(
                        "INSERT INTO code_index_files VALUES (?, ?, ?, ?, ?, ?)",
                        (key, relative, _language(relative), digest, size, _now()),
                    )
                    self._insert_file(connection, key, relative, content)
                # Do not remove entries that were merely absent from a
                # partial/cancelled traversal.  Deletions are committed only
                # after every discovered file has been processed successfully.
                if bool(traversal.get("complete", True)):
                    for relative in set(existing) - set(desired):
                        self._delete_file(connection, key, relative)
                final_status = "ready" if bool(traversal.get("complete", True)) else "partial"
                self._update_counts(connection, key, str(root), final_status, None)
            return self.status(workspace_id)
        except Exception as exc:
            self._set_status(key, str(root), "error", str(exc))
            raise CodeIndexError("Workspace indexing failed", code="index_failed") from exc

    def refresh_file(self, workspace_id: str, path: str) -> None:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        normalized = path.replace("\\", "/")
        allowed = {item.path for item in self.workspace_service.list_files(workspace_id) if item.kind == "file" and self._is_indexable_path(item.path)}
        if normalized not in allowed:
            self.remove_path(workspace_id, normalized)
            return
        try:
            content, size = self.workspace_service.read_file(workspace_id, normalized)
        except (WorkspaceError, OSError):
            self.remove_path(workspace_id, normalized)
            return
        digest = _content_hash(content)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT content_hash FROM code_index_files WHERE workspace_key = ? AND path = ?",
                (key, normalized),
            ).fetchone()
            if row and row["content_hash"] == digest:
                return
            self._delete_file(connection, key, normalized)
            connection.execute(
                "INSERT INTO code_index_files VALUES (?, ?, ?, ?, ?, ?)",
                (key, normalized, _language(normalized), digest, size, _now()),
            )
            self._insert_file(connection, key, normalized, content)
            self._update_counts(connection, key, str(root), "ready", None)

    def remove_path(self, workspace_id: str, path: str) -> None:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        normalized = path.replace("\\", "/").rstrip("/")
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT path FROM code_index_files WHERE workspace_key = ? AND (path = ? OR path LIKE ?)",
                (key, normalized, f"{normalized}/%"),
            ).fetchall()
            for row in rows:
                self._delete_file(connection, key, row["path"])
            self._update_counts(connection, key, str(root), "ready", None)

    def search(self, workspace_id: str, query: str, *, limit: int = 100) -> list[SearchResult]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        stop_words = {
            "a", "an", "and", "for", "in", "is", "of", "the", "to", "where",
            "find", "why", "does", "do", "did", "not", "this", "that", "what",
            "how", "which", "please", "help", "show", "tell", "me", "missing",
            "error", "issue", "problem", "work", "working", "doesnt", "cannot",
        }
        terms = [token for token in re.findall(r"[A-Za-z0-9_]+", query.lower()) if token not in stop_words][:12]
        if not terms:
            return []
        # AND provides precision first. When it produces no hits, rank chunks
        # matching any term so a multi-term query still finds useful context.
        match = " AND ".join(f'"{term.replace(chr(34), "")}"' for term in terms)
        with self._lock, self._connect() as connection:
            try:
                rows = connection.execute(
                    "SELECT path, content, COALESCE((SELECT MIN(c.line_start) FROM code_index_chunks c WHERE c.workspace_key=code_index_fts.workspace_key AND c.path=code_index_fts.path AND c.content=code_index_fts.content),1) AS line_start, bm25(code_index_fts) AS rank FROM code_index_fts WHERE code_index_fts MATCH ? AND workspace_key = ? ORDER BY rank LIMIT ?",
                    (match, key, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            if not rows:
                # FTS OR fallback also ranks paths and defined symbols; all SQL
                # search terms are quoted to prevent query syntax injection.
                try:
                    fallback_match = " OR ".join(f'"{term.replace(chr(34), "")}"' for term in terms)
                    rows = connection.execute(
                        "SELECT path, content, COALESCE((SELECT MIN(c.line_start) FROM code_index_chunks c WHERE c.workspace_key=code_index_fts.workspace_key AND c.path=code_index_fts.path AND c.content=code_index_fts.content),1) AS line_start, bm25(code_index_fts) AS rank FROM code_index_fts WHERE code_index_fts MATCH ? AND workspace_key = ? ORDER BY rank LIMIT ?",
                        (fallback_match, key, min(500, max(limit * 8, limit))),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = connection.execute(
                        "SELECT path, content, line_start, 0 AS rank FROM code_index_chunks WHERE workspace_key = ? AND (" + " OR ".join("content LIKE ?" for _ in terms) + ") LIMIT ?",
                        (key, *(f"%{term}%" for term in terms), min(500, max(limit * 8, limit))),
                    ).fetchall()
            symbol_names: dict[str, list[tuple[str, int]]] = {}
            if rows:
                paths = list(dict.fromkeys(str(row["path"]) for row in rows))[:200]
                path_clause = ",".join("?" for _ in paths)
                symbol_clause = " OR ".join("lower(name) LIKE ?" for _ in terms)
                symbol_rows = connection.execute(
                    f"SELECT path, name, line FROM code_index_symbols WHERE workspace_key = ? AND path IN ({path_clause}) AND ({symbol_clause}) LIMIT 200",
                    (key, *paths, *(f"%{term}%" for term in terms)),
                ).fetchall()
                for symbol in symbol_rows:
                    symbol_names.setdefault(str(symbol["path"]), []).append((str(symbol["name"]).casefold(), int(symbol["line"] or 1)))
        term_set = set(terms)
        results: list[SearchResult] = []
        scored: list[tuple[float, SearchResult]] = []
        query_folded = query.casefold()
        for row in rows:
            lines = row["content"].splitlines()
            hits = [(sum(term in value.casefold() for term in term_set), index, value) for index, value in enumerate(lines, 1)]
            _, line, preview = max(hits, default=(0, 1, lines[0] if lines else ""))
            path = row["path"]
            path_score = sum(term in path.casefold() for term in term_set) * 2
            symbol_score = 0
            for name, symbol_line in symbol_names.get(path, ()):
                if name in query_folded or any(term in name for term in term_set):
                    distance = abs(symbol_line - (int(row["line_start"] or 1) + line - 1))
                    if distance <= 120:
                        symbol_score += max(1, 30 - distance // 4)
            score = path_score + symbol_score + max(0, sum(term in row["content"].casefold() for term in term_set))
            scored.append((float(score), SearchResult(path=path, line=int(row["line_start"] or 1) + line - 1, preview=preview[:500])))
        scored.sort(key=lambda item: (-item[0], item[1].path.casefold(), item[1].line))
        return [item for _, item in scored[:limit]]

    def symbols(self, workspace_id: str, query: str = "", *, kind: str | None = None, path: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        pattern = f"%{query}%" if query else "%"
        clauses = ["workspace_key = ?", "name LIKE ?"]
        values: list[Any] = [key, pattern]
        if kind:
            clauses.append("kind = ?")
            values.append(kind)
        if path:
            clauses.append("path = ?")
            values.append(path.replace("\\", "/"))
        values.append(limit)
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT path, name, kind, line, column_number AS column, signature, container "
                f"FROM code_index_symbols WHERE {' AND '.join(clauses)} "
                "ORDER BY CASE WHEN lower(name)=lower(?) THEN 0 WHEN lower(name) LIKE lower(?) THEN 1 ELSE 2 END, name, path, line LIMIT ?", [*values[:-1], query, f"%{query}%", values[-1]]
            ).fetchall()
        return [dict(row) for row in rows]

    def context_chunks(self, workspace_id: str, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        results = self.search(workspace_id, query, limit=max(limit * 4, limit))
        if not results:
            return []
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT path, line_start, line_end, content FROM code_index_chunks "
                "WHERE workspace_key = ? ORDER BY path, line_start", (key,)
            ).fetchall()
        by_path: dict[str, list[Any]] = {}
        for row in rows:
            by_path.setdefault(str(row["path"]), []).append(row)
        selected = []
        seen_hashes: set[str] = set()
        per_path: dict[str, int] = {}
        max_per_path = 2
        for hit in results:
            row = next((item for item in by_path.get(hit.path, ()) if item["line_start"] <= hit.line <= item["line_end"]), None)
            if row is None or per_path.get(hit.path, 0) >= max_per_path:
                continue
            digest = _content_hash(row["content"])
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            content = row["content"]
            lines = content.splitlines()
            if len(lines) > 40:
                local = max(0, min(len(lines) - 1, hit.line - row["line_start"]))
                lo, hi = max(0, local - 18), min(len(lines), local + 22)
                content = "\n".join(lines[lo:hi])
                line_start, line_end = row["line_start"] + lo, row["line_start"] + hi - 1
            else:
                line_start, line_end = row["line_start"], row["line_end"]
            selected.append({"path": row["path"], "line_start": line_start,
                             "line_end": line_end, "content": redact_secrets(content), "content_hash": digest})
            per_path[hit.path] = per_path.get(hit.path, 0) + 1
            if len(selected) >= limit:
                break
        return selected

    def _set_status(self, key: str, root: str, status: str, error: str | None = None) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO code_index_workspaces(workspace_key, workspace_root, status, error) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(workspace_key) DO UPDATE SET workspace_root=excluded.workspace_root, status=excluded.status, error=excluded.error",
                (key, root, status, error),
            )

    def _is_indexable_path(self, relative: str) -> bool:
        normalized = relative.replace("\\", "/").lstrip("./")
        if normalized == ".mantis/memory.md" or normalized.startswith(".mantis/"):
            return False
        return not normalized.lower().endswith((".sqlite", ".sqlite3", ".db", ".sqlite-wal", ".sqlite-shm"))

    def _update_counts(self, connection: sqlite3.Connection, key: str, root: str, status: str, error: str | None) -> None:
        counts = connection.execute(
            "SELECT (SELECT COUNT(*) FROM code_index_files WHERE workspace_key = ?) AS files, "
            "(SELECT COUNT(*) FROM code_index_symbols WHERE workspace_key = ?) AS symbols, "
            "(SELECT COUNT(*) FROM code_index_chunks WHERE workspace_key = ?) AS chunks", (key, key, key)
        ).fetchone()
        connection.execute(
            "INSERT INTO code_index_workspaces(workspace_key, workspace_root, status, error, indexed_at, file_count, symbol_count, chunk_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(workspace_key) DO UPDATE SET status=excluded.status, error=excluded.error, indexed_at=excluded.indexed_at, file_count=excluded.file_count, symbol_count=excluded.symbol_count, chunk_count=excluded.chunk_count",
            (key, root, status, error, _now(), counts["files"], counts["symbols"], counts["chunks"]),
        )

    @staticmethod
    def _delete_file(connection: sqlite3.Connection, key: str, path: str) -> None:
        connection.execute("DELETE FROM code_index_symbols WHERE workspace_key = ? AND path = ?", (key, path))
        connection.execute("DELETE FROM code_index_chunks WHERE workspace_key = ? AND path = ?", (key, path))
        connection.execute("DELETE FROM code_index_fts WHERE workspace_key = ? AND path = ?", (key, path))
        connection.execute("DELETE FROM code_index_files WHERE workspace_key = ? AND path = ?", (key, path))

    def _insert_file(self, connection: sqlite3.Connection, key: str, path: str, content: str) -> None:
        for symbol in self._extract_symbols(path, content):
            connection.execute(
                "INSERT INTO code_index_symbols VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (key, path, symbol["name"], symbol["kind"], symbol["line"], symbol["column"], symbol["signature"], symbol["container"]),
            )
        lines = content.splitlines()
        start = 0
        while start < len(lines):
            end = min(len(lines), start + self.CHUNK_LINES)
            chunk = "\n".join(lines[start:end])
            digest = _content_hash(chunk)
            connection.execute("INSERT INTO code_index_chunks VALUES (?, ?, ?, ?, ?, ?)",
                               (key, path, start + 1, end, digest, chunk))
            connection.execute("INSERT INTO code_index_fts(workspace_key, path, content) VALUES (?, ?, ?)",
                               (key, path, chunk))
            if end == len(lines):
                break
            start = end - self.CHUNK_OVERLAP

    @staticmethod
    def _extract_symbols(path: str, content: str) -> list[dict[str, Any]]:
        symbols: list[dict[str, Any]] = []
        if Path(path).suffix.lower() == ".py":
            try:
                tree = ast.parse(content)
            except SyntaxError:
                tree = None
            if tree is not None:
                def visit(nodes: list[ast.stmt], container: str = "") -> None:
                    for node in nodes:
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            symbols.append({"name": node.name, "kind": "method" if container else "function", "line": node.lineno, "column": node.col_offset, "signature": node.name, "container": container})
                            visit(node.body, node.name)
                        elif isinstance(node, ast.ClassDef):
                            symbols.append({"name": node.name, "kind": "class", "line": node.lineno, "column": node.col_offset, "signature": node.name, "container": container})
                            visit(node.body, node.name)
                visit(tree.body)
                return symbols
        patterns = [
            (r"\bclass\s+([A-Za-z_$][\w$]*)", "class"),
            (r"\binterface\s+([A-Za-z_$][\w$]*)", "interface"),
            (r"\btype\s+([A-Za-z_$][\w$]*)", "type"),
            (r"\b(?:struct|trait|enum)\s+([A-Za-z_$][\w$]*)", "definition"),
            (r"\b(?:function|def|func)\s+([A-Za-z_$][\w$]*)", "function"),
        ]
        for number, line in enumerate(content.splitlines(), 1):
            for pattern, kind in patterns:
                match = re.search(pattern, line)
                if match:
                    symbols.append({"name": match.group(1), "kind": kind, "line": number, "column": match.start(1), "signature": line.strip()[:500], "container": ""})
        return symbols
