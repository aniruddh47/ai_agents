"""Workspace-scoped code indexing with a safe local SQLite fallback.

The index is derived cache data. WorkspaceService remains the authority for
authorization, ignore rules, sensitive files, symlinks and size limits.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sqlite3
import shutil
import subprocess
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


def _context_terms(query: str) -> list[str]:
    stop = {"a", "an", "and", "are", "as", "at", "be", "by", "change", "code", "do", "for", "from", "in", "into", "is", "it", "make", "of", "on", "or", "please", "project", "that", "the", "this", "to", "update", "use", "where", "with"}
    terms = list(dict.fromkeys(token for token in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", query) if token.casefold() not in stop))
    return sorted(terms, key=lambda term: ("_" not in term and not any(char.isupper() for char in term), -len(term)))[:8]


_TS_AST_SCRIPT = r'''const ts = require(process.env.MANTIS_TYPESCRIPT_PATH);
let raw = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', part => raw += part);
process.stdin.on('end', () => {
const inputs = JSON.parse(raw);
const output = {};
for (const [fileName, source] of Object.entries(inputs)) {
  const ext = fileName.toLowerCase().split('.').pop();
  const kind = ext === 'tsx' ? ts.ScriptKind.TSX : ext === 'jsx' ? ts.ScriptKind.JSX : ext === 'js' ? ts.ScriptKind.JS : ts.ScriptKind.TS;
  const sf = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true, kind);
  const lineAt = pos => sf.getLineAndCharacterOfPosition(pos).line + 1;
  const textOf = node => source.slice(node.getStart(sf), node.end);
  const nameOf = node => node.name && node.name.getText(sf) || '';
  const imports = sf.statements.filter(n => ts.isImportDeclaration(n) || ts.isImportEqualsDeclaration(n)).map(textOf);
  const declarations = [];
  const add = (node, kind, container = '') => {
    const start = node.getStart(sf), end = node.end;
    let name = nameOf(node);
    if (ts.isVariableDeclaration(node)) name = nameOf(node);
    if (!name) return;
    declarations.push({name, kind, container, start: lineAt(start), end: lineAt(Math.max(start, end - 1)), column: sf.getLineAndCharacterOfPosition(start).character, signature: textOf(node).split(/\r?\n/, 1)[0].slice(0, 500), content: textOf(node)});
  };
  const visit = (node, container = '') => {
    if (ts.isClassDeclaration(node) || ts.isClassExpression(node)) {
      add(node, 'class', container);
      const cls = nameOf(node) || container;
      for (const member of node.members) {
        if (ts.isMethodDeclaration(member) || ts.isConstructorDeclaration(member) || ts.isGetAccessorDeclaration(member) || ts.isSetAccessorDeclaration(member)) add(member, 'method', cls);
      }
      return;
    }
    if (ts.isFunctionDeclaration(node)) { add(node, 'function', container); return; }
    if (ts.isInterfaceDeclaration(node)) { add(node, 'interface', container); return; }
    if (ts.isTypeAliasDeclaration(node)) { add(node, 'type', container); return; }
    if (ts.isEnumDeclaration(node)) { add(node, 'enum', container); return; }
    if (ts.isVariableStatement(node)) {
      for (const declaration of node.declarationList.declarations) {
        const init = declaration.initializer;
        if (init && (ts.isArrowFunction(init) || ts.isFunctionExpression(init))) add(declaration, 'function', container);
      }
      return;
    }
    ts.forEachChild(node, child => visit(child, container));
  };
  for (const statement of sf.statements) visit(statement);
  output[fileName] = {imports, declarations, diagnostics: sf.parseDiagnostics.map(d => ({line: lineAt(d.start || 0), message: ts.flattenDiagnosticMessageText(d.messageText, ' ')}))};
}
console.log(JSON.stringify(output));
});'''


def _typescript_ast_many(sources: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Use the installed TypeScript compiler API without evaluating project code."""
    node = shutil.which("node")
    if not node:
        return {}
    project_root = Path(__file__).resolve().parents[2]
    candidates = (
        project_root / "frontend" / "mantis" / "node_modules" / "typescript" / "lib" / "typescript.js",
        project_root / "vscode-extension" / "node_modules" / "typescript" / "lib" / "typescript.js",
    )
    parser = next((candidate for candidate in candidates if candidate.is_file()), None)
    if parser is None:
        return {}
    try:
        result = subprocess.run(
            [node, "-e", _TS_AST_SCRIPT], input=json.dumps(sources), text=True,
            capture_output=True, timeout=10, check=False, shell=False,
            env={**os.environ, "MANTIS_TYPESCRIPT_PATH": str(parser)},
        )
        if result.returncode:
            return {}
        value = json.loads(result.stdout)
        return value if isinstance(value, dict) else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}


def _typescript_ast(path: str, content: str) -> dict[str, Any] | None:
    return _typescript_ast_many({path: content}).get(path)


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
        self._ts_ast_cache: dict[str, dict[str, Any]] = {}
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
                changed_ts = {
                    relative: content
                    for relative, (digest, _size, content) in desired.items()
                    if existing.get(relative) != digest
                    and Path(relative).suffix.lower() in {".ts", ".tsx", ".js", ".jsx"}
                }
                self._ts_ast_cache.update(_typescript_ast_many(changed_ts))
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

    def search(self, workspace_id: str, query: str, *, limit: int = 100, path_prefix: str = "", suffix: str = "") -> list[SearchResult]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        stop_words = {"a", "an", "and", "for", "in", "is", "of", "the", "to", "where"}
        terms = [token for token in re.findall(r"[A-Za-z0-9_]+", query.lower()) if token not in stop_words]
        if not terms:
            return []
        limit = max(1, min(limit, 5_000))
        escape_like = lambda value: value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        path_pattern = escape_like(path_prefix.replace("\\", "/").strip("/")) + "/%" if path_prefix.strip("/\\") else "%"
        suffix_pattern = "%" + escape_like(suffix if suffix.startswith(".") else ("." + suffix if suffix else ""))
        filters = "path LIKE ? ESCAPE '!' AND path LIKE ? ESCAPE '!'"
        filter_values = (path_pattern, suffix_pattern)
        match = " AND ".join(f'"{term.replace(chr(34), "")}"' for term in terms)
        with self._lock, self._connect() as connection:
            try:
                rows = connection.execute(
                    "SELECT path, content, line_start, bm25(code_index_fts) AS rank FROM code_index_fts "
                    f"WHERE code_index_fts MATCH ? AND workspace_key = ? AND {filters} ORDER BY rank LIMIT ?",
                    (match, key, *filter_values, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = connection.execute(
                    f"SELECT path, content, line_start, 0 AS rank FROM code_index_chunks WHERE workspace_key = ? AND {filters} AND content LIKE ? LIMIT ?",
                    (key, *filter_values, f"%{terms[0]}%", limit),
                ).fetchall()
        results: list[SearchResult] = []
        for row in rows:
            lines = row["content"].splitlines()
            offset = next((index for index, value in enumerate(lines)
                           if any(term.lower() in value.lower() for term in terms)), 0)
            results.append(SearchResult(path=row["path"], line=row["line_start"] + offset,
                                        preview=lines[offset][:500] if lines else ""))
        return results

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
                "ORDER BY name, path, line LIMIT ?", values
            ).fetchall()
        return [dict(row) for row in rows]

    def context_chunks(self, workspace_id: str, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        results = self.search(workspace_id, query, limit=limit)
        if not results:
            discovered: dict[tuple[str, int], SearchResult] = {}
            for term in _context_terms(query):
                for result in self.search(workspace_id, term, limit=max(8, limit * 2)):
                    discovered.setdefault((result.path, result.line), result)
                if len(discovered) >= limit:
                    break
            results = list(discovered.values())[:limit]
        if not results:
            return []
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        with self._lock, self._connect() as connection:
            selected = []
            for result in results:
                # AST chunks may carry duplicated import context, so source
                # line offsets in their text are not a reliable chunk locator.
                # Match the exact indexed preview first, then use the source
                # range as a compatibility fallback for old fixed-line chunks.
                row = connection.execute(
                    "SELECT path, line_start, line_end, content FROM code_index_chunks "
                    "WHERE workspace_key = ? AND path = ? AND instr(content, ?) > 0 "
                    "ORDER BY line_start LIMIT 1", (key, result.path, result.preview)
                ).fetchone()
                if row is None:
                    row = connection.execute(
                        "SELECT path, line_start, line_end, content FROM code_index_chunks "
                        "WHERE workspace_key = ? AND path = ? AND line_start <= ? AND line_end >= ? "
                        "ORDER BY line_start LIMIT 1", (key, result.path, result.line, result.line)
                    ).fetchone()
                if row:
                    selected.append({"path": row["path"], "line_start": row["line_start"],
                                     "line_end": row["line_end"], "content": redact_secrets(row["content"])})
                if len(selected) >= limit:
                    break
        return selected

    def all_chunks(self, workspace_id: str, *, limit: int = 2_000) -> list[dict[str, Any]]:
        """Return a bounded workspace-local chunk corpus for semantic ranking."""
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = _workspace_key(root)
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT path,line_start,line_end,content FROM code_index_chunks "
                "WHERE workspace_key=? ORDER BY path,line_start LIMIT ?", (key, max(1, min(10_000, int(limit))))
            ).fetchall()
        return [{"path": row["path"], "line_start": row["line_start"],
                 "line_end": row["line_end"], "content": redact_secrets(row["content"])}
                for row in rows]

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
        parsed = self._ts_ast_cache.pop(path, None)
        if parsed is None and Path(path).suffix.lower() in {".ts", ".tsx", ".js", ".jsx"}:
            parsed = _typescript_ast(path, content)
        for symbol in self._extract_symbols(path, content, parsed=parsed):
            connection.execute(
                "INSERT INTO code_index_symbols VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (key, path, symbol["name"], symbol["kind"], symbol["line"], symbol["column"], symbol["signature"], symbol["container"]),
            )
        for line_start, line_end, chunk in self._content_chunks(path, content, parsed=parsed):
            digest = _content_hash(chunk)
            connection.execute("INSERT INTO code_index_chunks VALUES (?, ?, ?, ?, ?, ?)",
                               (key, path, line_start, line_end, digest, chunk))
            connection.execute("INSERT INTO code_index_fts(workspace_key, path, content) VALUES (?, ?, ?)",
                               (key, path, chunk))

    def _content_chunks(self, path: str, content: str, *, parsed: dict[str, Any] | None = None) -> list[tuple[int, int, str]]:
        """Index Python definitions as AST chunks; retain bounded line chunks elsewhere."""
        lines = content.splitlines()
        if not lines:
            return [(1, 1, content)]
        if Path(path).suffix.lower() == ".py":
            try:
                tree = ast.parse(content)
                imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
                import_text = "\n".join("\n".join(lines[node.lineno - 1:node.end_lineno]) for node in imports)
                definitions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
                chunks: list[tuple[int, int, str]] = []
                for node in definitions:
                    start = min([node.lineno, *(item.lineno for item in getattr(node, "decorator_list", []))])
                    end = int(getattr(node, "end_lineno", node.lineno))
                    body = lines[start - 1:end]
                    if len(body) <= self.CHUNK_LINES:
                        chunk = (import_text + "\n\n" if import_text else "") + "\n".join(body)
                        chunks.append((start, end, chunk))
                    else:
                        offset = 0
                        while offset < len(body):
                            stop = min(len(body), offset + self.CHUNK_LINES)
                            chunk = (import_text + "\n\n" if import_text else "") + "\n".join(body[offset:stop])
                            chunks.append((start + offset, start + stop - 1, chunk))
                            if stop == len(body):
                                break
                            offset = stop - self.CHUNK_OVERLAP
                if chunks:
                    return chunks
            except SyntaxError:
                pass
        if Path(path).suffix.lower() in {".ts", ".tsx", ".js", ".jsx"}:
            parsed = parsed if parsed is not None else _typescript_ast(path, content)
            if parsed and parsed.get("declarations"):
                imports = "\n".join(parsed.get("imports") or [])
                chunks = []
                for declaration in parsed["declarations"]:
                    start, end = int(declaration["start"]), int(declaration["end"])
                    body = str(declaration["content"]).splitlines()
                    offset = 0
                    while offset < len(body):
                        stop = min(len(body), offset + self.CHUNK_LINES)
                        piece = "\n".join(body[offset:stop])
                        chunk = (imports + "\n\n" if imports else "") + piece
                        chunks.append((start + offset, min(end, start + stop - 1), chunk))
                        if stop == len(body):
                            break
                        offset = stop - self.CHUNK_OVERLAP
                if chunks:
                    return chunks
            # Graceful fallback for installations without Node/TypeScript.
            symbols = self._extract_symbols(path, content)
            starts = sorted({int(item["line"]) for item in symbols if 1 <= int(item["line"]) <= len(lines)})
            if starts:
                starts = sorted(set([1, *starts]))
                chunks = []
                for index, start in enumerate(starts):
                    end = starts[index + 1] - 1 if index + 1 < len(starts) else len(lines)
                    cursor = start
                    while cursor <= end:
                        stop = min(end, cursor + self.CHUNK_LINES - 1)
                        chunks.append((cursor, stop, "\n".join(lines[cursor - 1:stop])))
                        cursor = stop + 1
                return chunks
        chunks = []
        start = 0
        while start < len(lines):
            end = min(len(lines), start + self.CHUNK_LINES)
            chunks.append((start + 1, end, "\n".join(lines[start:end])))
            if end == len(lines):
                break
            start = end - self.CHUNK_OVERLAP
        return chunks

    @staticmethod
    def _extract_symbols(path: str, content: str, *, parsed: dict[str, Any] | None = None) -> list[dict[str, Any]]:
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
        if Path(path).suffix.lower() in {".ts", ".tsx", ".js", ".jsx"}:
            parsed = parsed if parsed is not None else _typescript_ast(path, content)
            if parsed is not None:
                return [{
                    "name": item["name"], "kind": item["kind"],
                    "line": item["start"], "column": item["column"],
                    "signature": item["signature"], "container": item["container"],
                } for item in parsed.get("declarations", [])]
        patterns = [
            (r"\bclass\s+([A-Za-z_$][\w$]*)", "class"),
            (r"\binterface\s+([A-Za-z_$][\w$]*)", "interface"),
            (r"\btype\s+([A-Za-z_$][\w$]*)", "type"),
            (r"\b(?:struct|trait|enum)\s+([A-Za-z_$][\w$]*)", "definition"),
            (r"\b(?:function|def|func)\s+([A-Za-z_$][\w$]*)", "function"),
            (r"\b(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)", "function"),
        ]
        for number, line in enumerate(content.splitlines(), 1):
            for pattern, kind in patterns:
                match = re.search(pattern, line)
                if match:
                    symbols.append({"name": match.group(1), "kind": kind, "line": number, "column": match.start(1), "signature": line.strip()[:500], "container": ""})
        return symbols
