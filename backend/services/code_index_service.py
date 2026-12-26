"""Persistent, incremental code indexing for Mantis workspaces."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.agents.development.schemas import SearchResult
from backend.core.security import redact_secrets

from .workspace_service import WorkspaceError, WorkspaceService


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _workspace_key(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).casefold().encode("utf-8")).hexdigest()


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _language(path: str) -> str:
    suffix = Path(path).suffix.lower()
    return {
        ".py": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".json": "json",
        ".md": "markdown",
        ".html": "html",
        ".css": "css",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".toml": "toml",
    }.get(suffix, suffix.lstrip(".") or "text")


class CodeIndexError(Exception):
    def __init__(self, message: str, *, code: str = "code_index_error"):
        super().__init__(message)
        self.code = code


class CodeIndexService:
    """Stores file metadata, symbols, and searchable chunks in a local SQLite database."""

    CHUNK_LINES = 80
    CHUNK_OVERLAP = 10
    EMBEDDING_DIMENSIONS = 256

    @staticmethod
    def _language(path: str) -> str:
        return _language(path)

    def __init__(self, workspace_service: WorkspaceService, db_path: str | Path | None = None):
        if db_path is None:
            data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis"
            db_path = data_dir / "code-index.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except (OSError, PermissionError):
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "code-index.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.workspace_service = workspace_service
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS workspaces (
                    workspace_key TEXT PRIMARY KEY,
                    workspace_root TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    indexed_at TEXT,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    symbol_count INTEGER NOT NULL DEFAULT 0,
                    chunk_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS files (
                    workspace_key TEXT NOT NULL REFERENCES workspaces(workspace_key) ON DELETE CASCADE,
                    path TEXT NOT NULL,
                    language TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    modified_at REAL NOT NULL,
                    indexed_at TEXT NOT NULL,
                    PRIMARY KEY (workspace_key, path)
                );
                CREATE TABLE IF NOT EXISTS symbols (
                    symbol_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_key TEXT NOT NULL,
                    path TEXT NOT NULL,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    line INTEGER NOT NULL,
                    column INTEGER NOT NULL,
                    signature TEXT NOT NULL,
                    container TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (workspace_key, path) REFERENCES files(workspace_key, path) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS symbols_lookup ON symbols(workspace_key, name, kind);
                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_key TEXT NOT NULL,
                    path TEXT NOT NULL,
                    line_start INTEGER NOT NULL,
                    line_end INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    content TEXT NOT NULL,
                    embedding_json TEXT NOT NULL DEFAULT '[]',
                    FOREIGN KEY (workspace_key, path) REFERENCES files(workspace_key, path) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS chunks_lookup ON chunks(workspace_key, path);
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    workspace_key UNINDEXED,
                    path UNINDEXED,
                    content,
                    tokenize='unicode61'
                );
                """
            )
            # Existing local indexes predate local vector retrieval. SQLite
            # does not support ADD COLUMN IF NOT EXISTS, so make this upgrade
            # explicit and backwards-compatible.
            columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(chunks)").fetchall()}
            if "embedding_json" not in columns:
                connection.execute("ALTER TABLE chunks ADD COLUMN embedding_json TEXT NOT NULL DEFAULT '[]'")

    def status(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM workspaces WHERE workspace_key = ?", (key,)).fetchone()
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
            "indexed_at": row["indexed_at"],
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
            files = [
                item
                for item in self.workspace_service.list_files(workspace_id)
                if item.kind == "file"
            ]
            desired: dict[str, tuple[str, int, float, str]] = {}
            for item in files:
                path = root / item.path
                try:
                    content = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                desired[item.path] = (
                    _content_hash(content),
                    len(content.encode("utf-8")),
                    path.stat().st_mtime,
                    content,
                )

            with self._lock, self._connect() as connection:
                existing = {
                    row["path"]: row["content_hash"]
                    for row in connection.execute(
                        "SELECT path, content_hash FROM files WHERE workspace_key = ?", (key,)
                    ).fetchall()
                }
                removed = set(existing) - set(desired)
                changed = {
                    path
                    for path, (content_hash, _, _, _) in desired.items()
                    if existing.get(path) != content_hash
                }
                for path in removed:
                    self._delete_file(connection, key, path)
                for path in sorted(changed):
                    content_hash, size, modified_at, content = desired[path]
                    self._delete_file(connection, key, path)
                    connection.execute(
                        """
                        INSERT INTO files (
                            workspace_key, path, language, content_hash, size, modified_at, indexed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (key, path, _language(path), content_hash, size, modified_at, _now()),
                    )
                    self._insert_file(connection, key, path, content)
                counts = connection.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM files WHERE workspace_key = ?) AS files,
                        (SELECT COUNT(*) FROM symbols WHERE workspace_key = ?) AS symbols,
                        (SELECT COUNT(*) FROM chunks WHERE workspace_key = ?) AS chunks
                    """,
                    (key, key, key),
                ).fetchone()
                connection.execute(
                    """
                    UPDATE workspaces
                    SET status = 'ready', error = NULL, indexed_at = ?, file_count = ?, symbol_count = ?, chunk_count = ?
                    WHERE workspace_key = ?
                    """,
                    (_now(), counts["files"], counts["symbols"], counts["chunks"], key),
                )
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
        content_hash = _content_hash(content)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT content_hash FROM files WHERE workspace_key = ? AND path = ?", (key, path)
            ).fetchone()
            if row and row["content_hash"] == content_hash:
                return
            self._delete_file(connection, key, path)
            connection.execute(
                """
                INSERT INTO files (
                    workspace_key, path, language, content_hash, size, modified_at, indexed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    path,
                    _language(path),
                    content_hash,
                    len(content.encode("utf-8")),
                    absolute.stat().st_mtime,
                    _now(),
                ),
            )
            self._insert_file(connection, key, path, content)
        self._update_counts(key)

    def remove_path(self, workspace_id: str, path: str) -> None:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        normalized = path.replace("\\", "/").rstrip("/")
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT path FROM files WHERE workspace_key = ? AND (path = ? OR path LIKE ?)",
                (key, normalized, f"{normalized}/%"),
            ).fetchall()
            for row in rows:
                self._delete_file(connection, key, row["path"])
        self._update_counts(key)

    def search(self, workspace_id: str, query: str, *, limit: int = 100) -> list[SearchResult]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        terms = [token for token in re.findall(r"[A-Za-z0-9_]+", query) if token]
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
        try:
            with self._lock, self._connect() as connection:
                rows = connection.execute(
                    "SELECT path, content, COALESCE((SELECT MIN(c.line_start) FROM chunks c WHERE c.workspace_key=chunks_fts.workspace_key AND c.path=chunks_fts.path AND c.content=chunks_fts.content),1) AS line_start, bm25(chunks_fts) AS rank FROM chunks_fts WHERE chunks_fts MATCH ? AND workspace_key = ? ORDER BY rank LIMIT ?",
                    (match, key, limit),
                ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        if not rows:
            # FTS OR fallback also ranks paths and defined symbols; all SQL
            # search terms are quoted to prevent query syntax injection.
            try:
                with self._lock, self._connect() as fallback_connection:
                    fallback_match = " OR ".join(f'"{term.replace(chr(34), "")}"' for term in terms)
                    rows = fallback_connection.execute(
                        "SELECT path, content, COALESCE((SELECT MIN(c.line_start) FROM chunks c WHERE c.workspace_key=chunks_fts.workspace_key AND c.path=chunks_fts.path AND c.content=chunks_fts.content),1) AS line_start, bm25(chunks_fts) AS rank FROM chunks_fts WHERE chunks_fts MATCH ? AND workspace_key = ? ORDER BY rank LIMIT ?",
                        (fallback_match, key, min(500, max(limit * 8, limit))),
                    ).fetchall()
            except sqlite3.OperationalError:
                with self._lock, self._connect() as fallback_connection:
                    rows = fallback_connection.execute(
                        "SELECT path, content, line_start, 0 AS rank FROM chunks WHERE workspace_key = ? AND (" + " OR ".join("content LIKE ?" for _ in terms) + ") LIMIT ?",
                        (key, *(f"%{term}%" for term in terms), min(500, max(limit * 8, limit))),
                    ).fetchall()
        symbol_names: dict[str, list[tuple[str, int]]] = {}
        if rows:
            with self._lock, self._connect() as symbol_connection:
                paths = list(dict.fromkeys(str(row["path"]) for row in rows))[:200]
                path_clause = ",".join("?" for _ in paths)
                symbol_clause = " OR ".join("lower(name) LIKE ?" for _ in terms)
                symbol_rows = symbol_connection.execute(
                    f"SELECT path, name, line FROM symbols WHERE workspace_key = ? AND path IN ({path_clause}) AND ({symbol_clause}) LIMIT 200",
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

    def symbols(self, workspace_id: str, query: str = "", *, limit: int = 100) -> list[dict[str, Any]]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        clauses = ["workspace_key = ?"]
        values: list[Any] = [key]
        if query.strip():
            clauses.append("(name LIKE ? COLLATE NOCASE OR path LIKE ? COLLATE NOCASE)")
            values.extend([f"%{query.strip()}%", f"%{query.strip()}%"])
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT path, name, kind, line, column AS column, signature, container "
                f"FROM symbols WHERE {' AND '.join(clauses)} "
                "ORDER BY CASE WHEN lower(name)=lower(?) THEN 0 WHEN lower(name) LIKE lower(?) THEN 1 ELSE 2 END, name, path, line LIMIT ?",
                [*values, query, f"%{query}%", min(max(limit, 1), 500)],
            ).fetchall()
        return [dict(row) for row in rows]

    def context_chunks(self, workspace_id: str, query: str, *, limit: int = 8,
                       signals: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Return hybrid lexical/vector matches with transparent ranking data.

        Embeddings are deterministic local feature vectors (tokens and character
        trigrams). They are persisted with each chunk, keep source code local,
        and complement FTS when a request uses a related spelling or identifier.
        """
        lexical = self.search(workspace_id, query, limit=max(limit * 6, limit))
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT path, line_start, line_end, content, embedding_json FROM chunks "
                "WHERE workspace_key = ? ORDER BY path, line_start", (key,)
            ).fetchall()
        if not rows:
            return []
        query_embedding = self._embedding(query)
        active_path = str((signals or {}).get("active_file") or "").replace("\\", "/")
        explicit_paths = {str(path).replace("\\", "/") for path in (signals or {}).get("explicit_paths", [])}
        candidates: list[tuple[float, Any, list[str]]] = []
        for row in rows:
            embedding = self._load_embedding(row["embedding_json"], row["content"])
            semantic = self._cosine(query_embedding, embedding)
            lexical_rank = next((index for index, item in enumerate(lexical)
                                 if item.path == str(row["path"]) and int(row["line_start"]) <= item.line <= int(row["line_end"])), None)
            lexical_score = float(len(lexical) - lexical_rank) if lexical_rank is not None else 0.0
            # Vector-only retrieval needs a meaningful similarity threshold;
            # this prevents an unrelated query from filling the prompt.
            if not lexical_score and semantic < 0.18:
                continue
            reasons: list[str] = []
            score = semantic * 10 + lexical_score
            if lexical_score:
                reasons.append("lexical match")
            if semantic >= 0.18:
                reasons.append("semantic match")
            if str(row["path"]).replace("\\", "/") == active_path:
                score += 3
                reasons.append("active file")
            if str(row["path"]).replace("\\", "/") in explicit_paths:
                score += 5
                reasons.append("explicit file")
            candidates.append((score, row, reasons))
        if not candidates:
            return []
        candidates.sort(key=lambda item: (-item[0], str(item[1]["path"]).casefold(), int(item[1]["line_start"])))
        selected = []
        seen_hashes: set[str] = set()
        per_path: dict[str, int] = {}
        max_per_path = 2
        for score, row, reasons in candidates:
            path = str(row["path"])
            if per_path.get(path, 0) >= max_per_path:
                continue
            digest = _content_hash(row["content"])
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            content = row["content"]
            lines = content.splitlines()
            if len(lines) > 40:
                local = 0
                matching = next((hit for hit in lexical if hit.path == path and row["line_start"] <= hit.line <= row["line_end"]), None)
                if matching is not None:
                    local = max(0, min(len(lines) - 1, matching.line - row["line_start"]))
                lo, hi = max(0, local - 18), min(len(lines), local + 22)
                content = "\n".join(lines[lo:hi])
                line_start, line_end = row["line_start"] + lo, row["line_start"] + hi - 1
            else:
                line_start, line_end = row["line_start"], row["line_end"]
            selected.append({"path": row["path"], "line_start": line_start,
                             "line_end": line_end, "content": redact_secrets(content), "content_hash": digest,
                             "score": round(score, 4), "reasons": reasons})
            per_path[path] = per_path.get(path, 0) + 1
            if len(selected) >= limit:
                break
        return selected

    @classmethod
    def _embedding(cls, content: str) -> list[float]:
        """A compact local embedding suitable for private, dependency-free retrieval."""
        vector = [0.0] * cls.EMBEDDING_DIMENSIONS
        normalized = content.casefold()
        tokens = re.findall(r"[a-z0-9_]+", normalized)
        features = tokens + [normalized[index:index + 3] for index in range(max(0, len(normalized) - 2))]
        for feature in features:
            if not feature:
                continue
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=4).digest()
            bucket = int.from_bytes(digest, "big") % cls.EMBEDDING_DIMENSIONS
            vector[bucket] += 1.0
        magnitude = sum(value * value for value in vector) ** 0.5
        return [value / magnitude for value in vector] if magnitude else vector

    @classmethod
    def _load_embedding(cls, encoded: str | None, content: str) -> list[float]:
        try:
            value = json.loads(encoded or "[]")
            if isinstance(value, list) and len(value) == cls.EMBEDDING_DIMENSIONS:
                return [float(item) for item in value]
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
        return cls._embedding(content)

    @staticmethod
    def _cosine(left: list[float], right: list[float]) -> float:
        return sum(a * b for a, b in zip(left, right))

    def _set_status(self, key: str, root: str, status: str, error: str | None = None) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO workspaces (workspace_key, workspace_root, status, error)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(workspace_key) DO UPDATE SET
                    workspace_root = excluded.workspace_root,
                    status = excluded.status,
                    error = excluded.error
                """,
                (key, root, status, error),
            )

    def _update_counts(self, key: str) -> None:
        with self._lock, self._connect() as connection:
            counts = connection.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM files WHERE workspace_key = ?) AS files,
                    (SELECT COUNT(*) FROM symbols WHERE workspace_key = ?) AS symbols,
                    (SELECT COUNT(*) FROM chunks WHERE workspace_key = ?) AS chunks
                """,
                (key, key, key),
            ).fetchone()
            connection.execute(
                """
                UPDATE workspaces
                SET status = 'ready', error = NULL, indexed_at = ?, file_count = ?, symbol_count = ?, chunk_count = ?
                WHERE workspace_key = ?
                """,
                (_now(), counts["files"], counts["symbols"], counts["chunks"], key),
            )

    def _delete_file(self, connection: sqlite3.Connection, key: str, path: str) -> None:
        connection.execute("DELETE FROM chunks WHERE workspace_key = ? AND path = ?", (key, path))
        connection.execute("DELETE FROM symbols WHERE workspace_key = ? AND path = ?", (key, path))
        connection.execute("DELETE FROM files WHERE workspace_key = ? AND path = ?", (key, path))
        connection.execute("DELETE FROM chunks_fts WHERE workspace_key = ? AND path = ?", (key, path))

    def _insert_file(self, connection: sqlite3.Connection, key: str, path: str, content: str) -> None:
        for symbol in self._symbols(path, content):
            connection.execute(
                """
                INSERT INTO symbols (
                    workspace_key, path, name, kind, line, column, signature, container
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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
            cursor = connection.execute(
                """
                INSERT INTO chunks (
                    workspace_key, path, line_start, line_end, content_hash, content, embedding_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (key, path, start + 1, end, _content_hash(chunk), chunk, json.dumps(self._embedding(chunk), separators=(",", ":"))),
            )
            connection.execute(
                "INSERT INTO chunks_fts(rowid, workspace_key, path, content) VALUES (?, ?, ?, ?)",
                (cursor.lastrowid, key, path, chunk),
            )
            if end == len(lines):
                break
            start = end - self.CHUNK_OVERLAP

    @staticmethod
    def _symbols(path: str, content: str) -> list[dict[str, Any]]:
        language = _language(path)
        if language == "python":
            return CodeIndexService._python_symbols(content)
        if language in {"javascript", "typescript"}:
            return CodeIndexService._web_symbols(content)
        return []

    @staticmethod
    def _python_symbols(content: str) -> list[dict[str, Any]]:
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return []
        output: list[dict[str, Any]] = []

        def visit(nodes: list[ast.stmt], container: str = "") -> None:
            for node in nodes:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = ast.unparse(node.args) if hasattr(ast, "unparse") else node.name
                    output.append({
                        "name": node.name,
                        "kind": "method" if container else "function",
                        "line": node.lineno,
                        "column": node.col_offset + 1,
                        "signature": f"{node.name}({args})",
                        "container": container,
                    })
                    visit(node.body, node.name)
                elif isinstance(node, ast.ClassDef):
                    output.append({
                        "name": node.name,
                        "kind": "class",
                        "line": node.lineno,
                        "column": node.col_offset + 1,
                        "signature": node.name,
                        "container": container,
                    })
                    visit(node.body, node.name)

        visit(tree.body)
        return output

    @staticmethod
    def _web_symbols(content: str) -> list[dict[str, Any]]:
        patterns = (
            ("function", re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)", re.M)),
            ("class", re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)", re.M)),
            ("interface", re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)", re.M)),
            ("type", re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*=", re.M)),
            ("enum", re.compile(r"^\s*(?:export\s+)?enum\s+([A-Za-z_$][\w$]*)", re.M)),
        )
        output: list[dict[str, Any]] = []
        for kind, pattern in patterns:
            for match in pattern.finditer(content):
                line = content.count("\n", 0, match.start()) + 1
                column = match.start() - content.rfind("\n", 0, match.start())
                name = match.group(1)
                signature = f"{name}({match.group(2)})" if kind == "function" and match.lastindex >= 2 else name
                output.append({
                    "name": name,
                    "kind": kind,
                    "line": line,
                    "column": column,
                    "signature": signature,
                    "container": "",
                })
        return sorted(output, key=lambda item: (item["line"], item["column"], item["name"]))
