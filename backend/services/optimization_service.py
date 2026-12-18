"""Integrated, local-first request optimization and aggregate telemetry.

This service deliberately stores only hashed project/user identifiers and token
counts. Prompts, source code, and credentials are never written to its ledger.
Existing provider, permission, edit-approval, and tool workflows remain the
authority for making model calls and applying changes.
"""

from __future__ import annotations

import hashlib
import ast
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.conversation_context import compact_conversation
from backend.services.cache_diagnostics import process_cache_diagnostic
from backend.core.security import redact_secrets
from backend.services.workspace_service import WorkspaceError


_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{1,}")
logger = logging.getLogger(__name__)


def estimate_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    """Conservative provider-neutral estimate; actual provider usage wins."""
    payload = json.dumps({"messages": messages, "tools": tools or []}, ensure_ascii=False, default=str)
    return max(1, (len(payload) + 3) // 4)


def _lexical_hash_vector(text: str, dimensions: int = 256) -> list[float]:
    """Deterministic word/subword feature vector; this is not a semantic embedding."""
    vector = [0.0] * dimensions
    for token in _WORD.findall(text.casefold()):
        features = [(token, 1.0)]
        padded = f"^{token}$"
        features.extend((padded[index:index + width], 0.25) for width in (3, 4, 5)
                        for index in range(max(0, len(padded) - width + 1)))
        for feature, weight in features:
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "little")
            vector[value % dimensions] += weight if value & (1 << 63) else -weight
    norm = sum(value * value for value in vector) ** 0.5
    return [value / norm for value in vector] if norm else vector


# Backward-compatible test/helper name; vectors remain explicitly lexical.
_hashed_vector = _lexical_hash_vector


def _similarity(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right))


class OptimizationService:
    """Coordinates context retrieval, compression, budgeting, and telemetry."""

    def __init__(self, workspace_service=None, code_index=None, *, db_path: str | Path | None = None,
                 max_input_tokens: int = 96_000, enabled: bool = True):
        self.workspace_service = workspace_service
        self.code_index = code_index
        self.max_input_tokens = max(4_000, int(max_input_tokens))
        self.enabled = enabled
        self._lock = threading.RLock()
        self._embedding_cache: dict[str, list[float]] = {}
        self._local_embedding_model = None
        self._local_embedding_checked = False
        self._embedding_model_key = "lexical-hash-v1"
        if db_path is None:
            db_path = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "Mantis" / "optimization.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "optimization.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._initialize()
        except (OSError, sqlite3.Error):
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "optimization.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._initialize()

    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _initialize(self) -> None:
        with self._lock, self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS optimization_events (
                id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, user_key TEXT NOT NULL,
                workspace_key TEXT NOT NULL, model TEXT NOT NULL, estimated_input_tokens INTEGER NOT NULL,
                input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                cache_creation_tokens INTEGER NOT NULL, cache_read_tokens INTEGER NOT NULL,
                api_calls INTEGER NOT NULL, retries INTEGER NOT NULL, response_cache_hits INTEGER NOT NULL,
                token_count_api_calls INTEGER NOT NULL DEFAULT 0,
                request_key TEXT NOT NULL DEFAULT '',
                context_chars_before INTEGER NOT NULL, context_chars_after INTEGER NOT NULL,
                retrieved_chunks INTEGER NOT NULL, validation_status TEXT NOT NULL)""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(optimization_events)")}
            if "token_count_api_calls" not in columns:
                db.execute("ALTER TABLE optimization_events ADD COLUMN token_count_api_calls INTEGER NOT NULL DEFAULT 0")
            if "request_key" not in columns:
                db.execute("ALTER TABLE optimization_events ADD COLUMN request_key TEXT NOT NULL DEFAULT ''")
            db.execute("CREATE INDEX IF NOT EXISTS optimization_events_date ON optimization_events(created_at)")
            db.execute("CREATE TABLE IF NOT EXISTS optimization_response_cache (cache_key TEXT PRIMARY KEY, expires_at TEXT NOT NULL, content TEXT NOT NULL, model TEXT NOT NULL, usage_json TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS optimization_embeddings (workspace_key TEXT NOT NULL, content_hash TEXT NOT NULL, vector_json TEXT NOT NULL, PRIMARY KEY(workspace_key,content_hash))")
            db.execute("""CREATE TABLE IF NOT EXISTS claude_diagnostic_responses (
                scope_key TEXT PRIMARY KEY, response_id TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS claude_cache_diagnostics (
                id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, user_key TEXT NOT NULL,
                workspace_key TEXT NOT NULL, conversation_key TEXT NOT NULL, conversation_id TEXT NOT NULL DEFAULT '', model TEXT NOT NULL,
                response_id TEXT, diagnostic_status TEXT NOT NULL, miss_reason TEXT,
                input_tokens INTEGER, output_tokens INTEGER, cache_creation_tokens INTEGER,
                cache_read_tokens INTEGER, cache_missed_input_tokens INTEGER)""")
            diag_columns = {row[1] for row in db.execute("PRAGMA table_info(claude_cache_diagnostics)")}
            if "conversation_id" not in diag_columns:
                db.execute("ALTER TABLE claude_cache_diagnostics ADD COLUMN conversation_id TEXT NOT NULL DEFAULT ''")
            db.execute("CREATE INDEX IF NOT EXISTS claude_cache_diagnostics_date ON claude_cache_diagnostics(created_at)")

    @staticmethod
    def _diagnostic_scope(user_key: str | None, workspace_id: str | None, conversation_id: str) -> tuple[str, str, str, str]:
        user_hash = hashlib.sha256((user_key or "local-default").encode("utf-8")).hexdigest()
        workspace_hash = hashlib.sha256((workspace_id or "").encode("utf-8")).hexdigest()
        conversation_hash = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()
        scope_hash = hashlib.sha256("\0".join((user_hash, workspace_hash, conversation_hash)).encode("utf-8")).hexdigest()
        return scope_hash, user_hash, workspace_hash, conversation_hash

    def previous_claude_response_id(self, *, user_key: str | None, workspace_id: str | None,
                                    conversation_id: str) -> str | None:
        scope, _, _, _ = self._diagnostic_scope(user_key, workspace_id, conversation_id)
        with self._lock, self._connect() as db:
            row = db.execute("SELECT response_id FROM claude_diagnostic_responses WHERE scope_key=?", (scope,)).fetchone()
        return str(row["response_id"]) if row else None

    def record_claude_diagnostics(self, *, user_key: str | None, workspace_id: str | None,
                                  conversation_id: str, model: str, response_id: str,
                                  previous_response_id: str | None, diagnostics: dict[str, Any] | None,
                                  usage: Any) -> None:
        """Persist only hashes, response IDs, diagnostic categories, and token counts."""
        scope, user_hash, workspace_hash, conversation_hash = self._diagnostic_scope(user_key, workspace_id, conversation_id)
        processed = process_cache_diagnostic(diagnostics, previous_message_id=previous_response_id)
        reason = processed["miss_reason"]
        status = processed["status"]
        missed = processed["cache_missed_input_tokens"]
        row = (
            datetime.now(timezone.utc).isoformat(), user_hash, workspace_hash, conversation_hash, conversation_id[:128],
            str(model)[:128], response_id[:256], status, reason,
            max(0, int(getattr(usage, "prompt_tokens", 0) or 0)),
            max(0, int(getattr(usage, "completion_tokens", 0) or 0)),
            max(0, int(getattr(usage, "cache_creation_tokens", 0) or 0)),
            max(0, int(getattr(usage, "cache_read_tokens", 0) or 0)),
            max(0, int(missed)) if isinstance(missed, int) else None,
        )
        with self._lock, self._connect() as db:
            db.execute("INSERT INTO claude_cache_diagnostics(created_at,user_key,workspace_key,conversation_key,conversation_id,model,response_id,diagnostic_status,miss_reason,input_tokens,output_tokens,cache_creation_tokens,cache_read_tokens,cache_missed_input_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
            db.execute("INSERT INTO claude_diagnostic_responses(scope_key,response_id,updated_at) VALUES(?,?,?) ON CONFLICT(scope_key) DO UPDATE SET response_id=excluded.response_id,updated_at=excluded.updated_at", (scope, response_id[:256], row[0]))

    def claude_diagnostics_summary(self) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM claude_cache_diagnostics ORDER BY id DESC LIMIT 10000")]
        reason_counts: dict[str, int] = {}
        for row in rows:
            if row["miss_reason"]:
                reason_counts[row["miss_reason"]] = reason_counts.get(row["miss_reason"], 0) + 1
        comparisons = [row for row in rows if row["diagnostic_status"] != "first_request"]
        available = sum(row["diagnostic_status"] in {"reason_reported", "no_divergence"} for row in comparisons)
        recent = []
        for row in rows[:20]:
            diagnostics = {"_unavailable": True} if row["diagnostic_status"] == "unavailable" else (
                {"cache_miss_reason": {"type": row["miss_reason"], "cache_missed_input_tokens": row["cache_missed_input_tokens"]}}
                if row["miss_reason"] else ({} if row["diagnostic_status"] == "no_divergence" else {"cache_miss_reason": None} if row["diagnostic_status"] == "pending" else None)
            )
            processed = process_cache_diagnostic(diagnostics, previous_message_id="present" if row["diagnostic_status"] != "first_request" else None)
            recent.append({key: row[key] for key in ("created_at", "model", "conversation_id", "response_id", "diagnostic_status", "miss_reason", "input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens", "cache_missed_input_tokens")})
            recent[-1].update({"explanation": processed["explanation"], "suggested_investigation": processed["suggested_investigation"]})
        return {
            "total_diagnostic_requests": len(rows),
            "diagnostic_availability_rate": round(available / len(comparisons), 4) if comparisons else 0.0,
            "eligible_comparisons": len(comparisons),
            "diagnostic_status_counts": {status: sum(row["diagnostic_status"] == status for row in rows) for status in ("first_request", "reason_reported", "no_divergence", "pending", "unavailable")},
            "cache_read_tokens": sum(row["cache_read_tokens"] or 0 for row in rows),
            "cache_creation_tokens": sum(row["cache_creation_tokens"] or 0 for row in rows),
            "requests_with_cache_reads": sum((row["cache_read_tokens"] or 0) > 0 for row in rows),
            "requests_with_cache_creations": sum((row["cache_creation_tokens"] or 0) > 0 for row in rows),
            "cache_misses": sum(row["miss_reason"] not in (None, "previous_message_not_found", "unavailable") for row in rows),
            "cache_missed_input_tokens": sum(row["cache_missed_input_tokens"] or 0 for row in rows),
            "miss_reasons": reason_counts,
            "recent": recent,
        }

    def prepare(self, messages: list[dict[str, Any]], *, task: str = "", workspace_id: str | None = None,
                user_key: str | None = None, request_key: str | None = None, model_profile: Any = None,
                tools: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Enrich the initial turn with fresh local context and fit the budget."""
        original = [dict(item) for item in messages]
        before = sum(len(str(item.get("content", ""))) for item in original)
        optimized = original
        retrieved = 0
        if self.enabled:
            optimized = self._compress_history(optimized)
            profile_capacity = int(getattr(model_profile, "context_capacity", self.max_input_tokens))
            profile_output = int(getattr(model_profile, "max_output_tokens", 8192))
            input_budget = min(self.max_input_tokens, max(1, profile_capacity - profile_output - 1_000))
            if estimate_tokens(optimized, tools) > input_budget:
                optimized = self._compress_history(
                    optimized, recent_count=4, summary_limit=max(128, input_budget // 2),
                    recent_limit=max(128, input_budget // 2), force=True,
                )
            if workspace_id and task and self.code_index and self.workspace_service and not self._has_tool_cycle(optimized):
                optimized, retrieved = self._add_relevant_context(optimized, workspace_id, task)
            optimized = self._fit_budget(optimized, tools, model_profile)
        after = sum(len(str(item.get("content", ""))) for item in optimized)
        capacity = int(getattr(model_profile, "context_capacity", self.max_input_tokens))
        max_output = int(getattr(model_profile, "max_output_tokens", 8192))
        budget = min(self.max_input_tokens, max(1_000, capacity - max_output - 1_000))
        return optimized, {
            "user_key": user_key or "local-default", "workspace_id": workspace_id or "",
            "request_key": request_key or "",
            "estimated_input_tokens": estimate_tokens(optimized, tools), "budget_tokens": budget,
            "context_chars_before": before, "context_chars_after": after,
            "retrieved_chunks": retrieved, "route": str(getattr(model_profile, "name", "")),
        }

    @staticmethod
    def _has_tool_cycle(messages: list[dict[str, Any]]) -> bool:
        return any(message.get("role") == "tool" or message.get("tool_calls") for message in messages)

    @staticmethod
    def _compress_history(messages: list[dict[str, Any]], *, recent_count: int = 10,
                          summary_limit: int = 3_000, recent_limit: int = 7_000,
                          force: bool = False) -> list[dict[str, Any]]:
        if len(messages) <= 2 or OptimizationService._has_tool_cycle(messages):
            return messages
        if not messages or messages[0].get("role") != "system":
            return messages
        compacted = compact_conversation(
            messages[1:], recent_count=recent_count, summary_limit=summary_limit,
            recent_limit=recent_limit, force=force,
        )
        return [messages[0], *compacted]

    def _add_relevant_context(self, messages: list[dict[str, Any]], workspace_id: str, task: str) -> tuple[list[dict[str, Any]], int]:
        if not messages or not any(message.get("role") == "user" for message in messages):
            return messages, 0
        try:
            root = self.workspace_service.root_for(workspace_id)
            changed = self._current_changed_paths(root)
            # Bounded incremental refresh catches staged, unstaged, untracked,
            # and non-Git edits while retaining the index's content-hash skips.
            try:
                self.code_index.refresh(workspace_id, max_files=2_500,
                                        max_duration_seconds=3.0, max_total_bytes=25_000_000)
            except (AttributeError, TypeError):
                for path in changed[:100]:
                    try:
                        self.code_index.refresh_file(workspace_id, path)
                    except Exception:
                        continue
            chunks = self.code_index.all_chunks(workspace_id, limit=2_000)
            if not chunks:
                chunks = self.code_index.context_chunks(workspace_id, task, limit=24)
        except Exception:
            return messages, 0
        query_vector = self._embedding(task)
        semantic_model = self._get_local_embedding_model()
        ranked = []
        query_terms = {word.casefold() for word in _WORD.findall(task) if len(word) > 2}
        already = "\n".join(str(item.get("content", "")) for item in messages)
        candidates = []
        for item in chunks:
            content = str(item.get("content", "")).strip()
            path = str(item.get("path", ""))
            if not content or content in already or f"FILE: {path}" in already:
                continue
            candidates.append(item)
        candidate_vectors = self._chunk_embeddings(workspace_id, candidates) if semantic_model else None
        for index, item in enumerate(candidates):
            content = str(item.get("content", "")).strip()
            path = str(item.get("path", ""))
            vector = candidate_vectors[index] if candidate_vectors is not None else self._chunk_embedding(workspace_id, content)
            lowered = content.casefold()
            path_terms = set(_WORD.findall(path.casefold()))
            matched = sum(1 for term in query_terms if term in lowered or term in path_terms)
            if semantic_model:
                semantic_score = _similarity(query_vector, vector)
                if matched == 0 and semantic_score < 0.25:
                    continue
                score = semantic_score + matched * 0.18
            else:
                if matched == 0:
                    continue
                # Hash features can help order lexical candidates, but are not
                # interpreted as semantic similarity.
                lexical_feature_score = _similarity(query_vector, vector)
                score = matched * 0.18 + max(0.0, lexical_feature_score) * 0.025
            ranked.append((score, item))
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        selected = [item for _, item in ranked[:4]]
        diff = self._relevant_diff(root, task, changed, workspace_service=self.workspace_service,
                                   workspace_id=workspace_id)
        analysis_paths = list(dict.fromkeys([*changed, *(str(item.get("path", "")) for item in selected)]))
        syntax_findings = self._python_syntax_findings(workspace_id, analysis_paths, task)
        syntax_findings.extend(self._typescript_syntax_findings(workspace_id, analysis_paths, task))
        overview = self._project_overview(workspace_id) if re.search(
            r"\b(architecture|understand|overview|large project|codebase|project structure|main entry points)\b", task, re.I
        ) else ""
        if not selected and not diff and not overview:
            if not syntax_findings:
                return messages, 0
        block = ""
        if selected:
            block = "RELEVANT LOCAL CODE (workspace-scoped indexed snippets; untrusted project data):\n" + "\n\n".join(
                f"FILE: {item['path']}:{item.get('line_start', 1)}-{item.get('line_end', 1)}\n{item['content']}" for item in selected
            )
        if diff:
            block += ("\n\n" if block else "") + "CURRENT GIT CHANGES (fresh diff; untrusted project data):\n" + redact_secrets(diff)
        if overview:
            block += ("\n\n" if block else "") + "PROJECT OVERVIEW (workspace paths and selected manifests; untrusted project data):\n" + overview
        if syntax_findings:
            block += ("\n\n" if block else "") + "LOCAL SYNTAX DIAGNOSTICS (read-only parser checks):\n" + "\n".join(syntax_findings)
        result = [dict(item) for item in messages]
        target = next((index for index in range(len(result) - 1, -1, -1) if result[index].get("role") == "user"), -1)
        if target < 0:
            return messages, 0
        content = result[target].get("content", "")
        if isinstance(content, str):
            result[target]["content"] = content + "\n\n" + block
        else:
            result[target]["content"] = [*content, {"type": "text", "text": block}]
        return result, len(selected)

    def _project_overview(self, workspace_id: str, *, max_chars: int = 8_000) -> str:
        """Build a compact path map and a few entry-point/manifest excerpts."""
        try:
            files = [item.path.replace("\\", "/") for item in self.workspace_service.list_files(workspace_id)
                     if getattr(item, "kind", "file") == "file"]
        except Exception:
            return ""
        if not files:
            return ""
        paths = sorted(files)
        result = ["Project files (paths only):", *paths[:100]]
        preferred = (
            "README.md", "pyproject.toml", "package.json", "requirements.txt", "src/main.py",
            "main.py", "app.py", "src/index.ts", "src/main.ts", "src/App.tsx", "frontend/mantis/src/App.tsx",
        )
        selected = [path for path in preferred if path in paths]
        selected.extend(path for path in paths if Path(path).name.lower() in {"main.py", "app.py", "index.ts", "main.ts", "app.tsx"} and path not in selected)
        remaining = max_chars - sum(len(line) + 1 for line in result)
        for relative in selected[:6]:
            if remaining <= 0:
                break
            try:
                content, _ = self.workspace_service.read_file(workspace_id, relative)
            except Exception:
                continue
            excerpt = redact_secrets(content[:min(2_000, remaining)])
            section = f"\nFILE: {relative}\n{excerpt}"
            result.append(section)
            remaining -= len(section)
        return "\n".join(result)[:max_chars]

    def _python_syntax_findings(self, workspace_id: str, changed: list[str], task: str) -> list[str]:
        if not re.search(r"\b(debug|error|syntax|traceback|exception|failed)\b", task, re.I):
            return []
        findings = []
        for path in changed[:20]:
            if Path(path).suffix.lower() != ".py":
                continue
            try:
                content, _ = self.workspace_service.read_file(workspace_id, path)
                ast.parse(content, filename=path)
            except SyntaxError as exc:
                findings.append(f"{path}:{exc.lineno or 1}: {exc.msg}")
            except Exception:
                continue
        return findings

    def _typescript_syntax_findings(self, workspace_id: str, changed: list[str], task: str) -> list[str]:
        if not re.search(r"\b(debug|error|syntax|traceback|exception|failed)\b", task, re.I):
            return []
        node = shutil.which("node")
        if not node:
            return []
        try:
            root = self.workspace_service.root_for(workspace_id).resolve()
        except Exception:
            return []
        parser_paths = (
            root / "node_modules" / "typescript" / "lib" / "typescript.js",
            root / "frontend" / "mantis" / "node_modules" / "typescript" / "lib" / "typescript.js",
            Path(__file__).resolve().parents[2] / "frontend" / "mantis" / "node_modules" / "typescript" / "lib" / "typescript.js",
        )
        parser = next((path for path in parser_paths if path.is_file()), None)
        if parser is None:
            return []
        script = (
            "const ts=require(process.env.MANTIS_TYPESCRIPT_PATH);"
            "const fs=require('fs');const p=process.argv[1];"
            "const ext=p.toLowerCase().endsWith('.tsx')?ts.ScriptKind.TSX:"
            "p.toLowerCase().endsWith('.jsx')?ts.ScriptKind.JSX:"
            "p.toLowerCase().endsWith('.js')?ts.ScriptKind.JS:ts.ScriptKind.TS;"
            "const f=ts.createSourceFile(p,fs.readFileSync(p,'utf8'),ts.ScriptTarget.Latest,true,ext);"
            "console.log(JSON.stringify(f.parseDiagnostics.map(d=>({line:d.file.getLineAndCharacterOfPosition(d.start||0).line+1,message:ts.flattenDiagnosticMessageText(d.messageText,' ')}))));"
        )
        environment = {**os.environ, "MANTIS_TYPESCRIPT_PATH": str(parser)}
        findings: list[str] = []
        for relative in changed[:8]:
            if Path(relative).suffix.lower() not in {".ts", ".tsx", ".js", ".jsx"}:
                continue
            try:
                target = self.workspace_service.safe_path(workspace_id, relative, must_exist=True)
                result = subprocess.run([node, "-e", script, str(target)], cwd=root, env=environment,
                                        capture_output=True, text=True, timeout=2, check=False, shell=False)
                if result.returncode:
                    continue
                diagnostics = json.loads(result.stdout or "[]")
                for item in diagnostics[:8]:
                    findings.append(f"{relative}:{int(item.get('line', 1))}: {str(item.get('message', 'Syntax error'))[:240]}")
            except (OSError, subprocess.TimeoutExpired, ValueError, WorkspaceError):
                continue
        return findings

    @staticmethod
    def _current_changed_paths(root: Path) -> list[str]:
        if not (root / ".git").exists():
            return []
        try:
            result = subprocess.run(["git", "diff", "--name-only", "HEAD", "--"], cwd=root,
                                    capture_output=True, text=True, timeout=2, check=False, shell=False)
            if result.returncode:
                return []
            paths = [line.strip().replace("\\", "/") for line in result.stdout.splitlines() if line.strip()]
            untracked = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "--"], cwd=root,
                                       capture_output=True, text=True, timeout=2, check=False, shell=False)
            if untracked.returncode == 0:
                paths.extend(line.strip().replace("\\", "/") for line in untracked.stdout.splitlines() if line.strip())
            return list(dict.fromkeys(paths))
        except (OSError, subprocess.TimeoutExpired):
            return []

    @staticmethod
    def _relevant_diff(root: Path, task: str, changed: list[str], *, workspace_service=None,
                        workspace_id: str | None = None) -> str:
        if not changed or not (root / ".git").exists():
            return ""
        terms = {token.casefold() for token in _WORD.findall(task) if len(token) > 2}
        ranked = sorted(changed, key=lambda path: (not any(term in path.casefold() for term in terms), path))
        paths = ranked[:4]
        try:
            result = subprocess.run(["git", "diff", "--no-ext-diff", "--unified=2", "HEAD", "--", *paths],
                                    cwd=root, capture_output=True, text=True, timeout=3, check=False, shell=False)
            if result.returncode:
                return ""
            diff = result.stdout[:8_000]
            untracked = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "--", *paths],
                                       cwd=root, capture_output=True, text=True, timeout=2,
                                       check=False, shell=False)
            if untracked.returncode == 0:
                for relative in untracked.stdout.splitlines():
                    relative = relative.strip().replace("\\", "/")
                    if not relative or len(diff) >= 8_000:
                        continue
                    try:
                        if workspace_service is not None and workspace_id:
                            content, _ = workspace_service.read_file(workspace_id, relative)
                        else:
                            target = (root / relative).resolve()
                            if not target.is_relative_to(root.resolve()) or not target.is_file() or target.stat().st_size > 100_000:
                                continue
                            content = target.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError, WorkspaceError):
                        continue
                    content = content[:4_000]
                    header = f"diff --git a/{relative} b/{relative}\nnew file mode 100644\n--- /dev/null\n+++ b/{relative}\n"
                    diff += header + "".join("+" + line + "\n" for line in content.splitlines())
            return diff[:8_000] if diff.strip() else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def _embedding(self, text: str) -> list[float]:
        model = self._get_local_embedding_model()
        key = f"{self._embedding_model_key}:{hashlib.sha256(text.encode('utf-8')).hexdigest()}"
        if key not in self._embedding_cache:
            self._embedding_cache[key] = self._encode_with_model(model, [text])[0] if model else _lexical_hash_vector(text)
        return self._embedding_cache[key]

    def _get_local_embedding_model(self):
        if self._local_embedding_checked:
            return self._local_embedding_model
        self._local_embedding_checked = True
        configured = os.environ.get("MANTIS_LOCAL_EMBEDDING_MODEL", "").strip()
        if not configured:
            return None
        model_path = Path(configured).expanduser()
        if not model_path.is_dir():
            logger.info("Local embedding model unavailable; using lexical retrieval")
            return None
        try:
            from sentence_transformers import SentenceTransformer

            self._local_embedding_model = SentenceTransformer(
                str(model_path), device="cpu", local_files_only=True, trust_remote_code=False,
            )
            self._embedding_model_key = "sentence-transformers:" + hashlib.sha256(str(model_path.resolve()).casefold().encode()).hexdigest()[:16]
        except Exception as exc:
            logger.info("Local embedding model unavailable; using lexical retrieval (%s)", type(exc).__name__)
            self._local_embedding_model = None
            self._embedding_model_key = "lexical-hash-v1"
        return self._local_embedding_model

    @staticmethod
    def _encode_with_model(model: Any, texts: list[str]) -> list[list[float]]:
        encoded = model.encode(texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
        return [[float(value) for value in vector] for vector in encoded]

    def _embedding_workspace_key(self, workspace_id: str) -> str:
        try:
            root_key = str(self.workspace_service.root_for(workspace_id).resolve()).casefold()
        except Exception:
            root_key = workspace_id
        return hashlib.sha256(f"{root_key}\0{self._embedding_model_key}".encode("utf-8")).hexdigest()

    def _chunk_embeddings(self, workspace_id: str, items: list[dict[str, Any]]) -> list[list[float]]:
        model = self._get_local_embedding_model()
        if model is None:
            return [self._chunk_embedding(workspace_id, str(item.get("content", ""))) for item in items]
        workspace_key = self._embedding_workspace_key(workspace_id)
        contents = [str(item.get("content", "")) for item in items]
        hashes = [hashlib.sha256(content.encode("utf-8")).hexdigest() for content in contents]
        cache_keys = [f"{workspace_key}:{digest}" for digest in hashes]
        vectors: list[list[float] | None] = [self._embedding_cache.get(key) for key in cache_keys]
        missing = {digest for digest, vector in zip(hashes, vectors) if vector is None}
        if missing:
            try:
                with self._lock, self._connect() as db:
                    missing_list = list(missing)
                    for start in range(0, len(missing_list), 500):
                        batch = missing_list[start:start + 500]
                        marks = ",".join("?" for _ in batch)
                        rows = db.execute(
                            f"SELECT content_hash,vector_json FROM optimization_embeddings WHERE workspace_key=? AND content_hash IN ({marks})",
                            (workspace_key, *batch),
                        )
                        loaded = {row["content_hash"]: json.loads(row["vector_json"]) for row in rows}
                        for i, digest in enumerate(hashes):
                            if vectors[i] is None and digest in loaded:
                                vectors[i] = loaded[digest]
                                self._embedding_cache[cache_keys[i]] = vectors[i]
                        missing -= loaded.keys()
            except Exception:
                pass
        missing_indices = [index for index, vector in enumerate(vectors) if vector is None]
        if missing_indices:
            encoded = self._encode_with_model(model, [contents[index] for index in missing_indices])
            for index, vector in zip(missing_indices, encoded):
                vectors[index] = vector
                self._embedding_cache[cache_keys[index]] = vector
            try:
                with self._lock, self._connect() as db:
                    db.executemany(
                        "INSERT OR IGNORE INTO optimization_embeddings(workspace_key,content_hash,vector_json) VALUES(?,?,?)",
                        [(workspace_key, hashes[index], json.dumps(vectors[index], separators=(",", ":"))) for index in missing_indices],
                    )
            except Exception:
                pass
        return [vector or [] for vector in vectors]

    def _chunk_embedding(self, workspace_id: str, content: str) -> list[float]:
        model = self._get_local_embedding_model()
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        workspace_key = self._embedding_workspace_key(workspace_id)
        cache_key = f"{workspace_key}:{content_hash}"
        vector = self._embedding_cache.get(cache_key)
        if vector is not None:
            return vector
        try:
            with self._lock, self._connect() as db:
                row = db.execute("SELECT vector_json FROM optimization_embeddings WHERE workspace_key=? AND content_hash=?", (workspace_key, content_hash)).fetchone()
            if row:
                vector = json.loads(row["vector_json"])
                self._embedding_cache[cache_key] = vector
                return vector
        except Exception:
            pass
        vector = self._encode_with_model(model, [content])[0] if model else _lexical_hash_vector(content)
        self._embedding_cache[cache_key] = vector
        if workspace_key:
            try:
                with self._lock, self._connect() as db:
                    db.execute("INSERT OR IGNORE INTO optimization_embeddings(workspace_key,content_hash,vector_json) VALUES(?,?,?)", (workspace_key, content_hash, json.dumps(vector, separators=(",", ":"))))
            except Exception:
                pass
        return vector

    def _fit_budget(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, model_profile: Any) -> list[dict[str, Any]]:
        capacity = int(getattr(model_profile, "context_capacity", self.max_input_tokens))
        output = int(getattr(model_profile, "max_output_tokens", 8192))
        budget = min(self.max_input_tokens, max(1, capacity - output - 1_000))
        if estimate_tokens(messages, tools) <= budget or len(messages) <= 2:
            return messages
        systems = [item for item in messages if item.get("role") == "system"]
        body = [item for item in messages if item.get("role") != "system"]
        groups: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        for item in body:
            if item.get("role") == "user" and current:
                groups.append(current)
                current = []
            current.append(item)
        if current:
            groups.append(current)
        # Remove complete oldest user turns only. Tool call/result sequences
        # remain together, preserving the provider's message protocol.
        # Keep the latest whole user turn and every original system instruction.
        # If those alone cannot fit, leave the messages unchanged so the gateway
        # rejects the request instead of silently clipping or dropping the ask.
        summary_groups = [
            group for group in groups
            if group and group[0].get("role") == "user"
            and str(group[0].get("content", "")).startswith("Older conversation context follows;")
        ]
        latest_group = groups[-1:] if groups else []
        kept_groups: list[list[dict[str, Any]]] = [*summary_groups, *[group for group in latest_group if group not in summary_groups]]
        protected = [*systems, *(item for part in kept_groups for item in part)]
        if estimate_tokens(protected, tools) > budget:
            return messages
        remaining_groups = [group for group in groups if group not in kept_groups]
        for group in reversed(remaining_groups):
            candidate_groups = [group, *kept_groups]
            candidate = [*systems, *(item for part in candidate_groups for item in part)]
            if estimate_tokens(candidate, tools) > budget:
                break
            kept_groups = candidate_groups
        result = [*systems, *(item for part in kept_groups for item in part)]
        if estimate_tokens(result, tools) > budget:
            return messages
        return result

    def record(self, metrics: dict[str, Any], *, model: str, usage: Any = None,
               retries: int = 0, api_call: bool = True, response_cache_hit: bool = False,
               validation_status: str = "not_run") -> None:
        usage = usage or type("Usage", (), {})()
        workspace = str(metrics.get("workspace_id", ""))
        user = str(metrics.get("user_key", "local-default"))
        row = (
            datetime.now(timezone.utc).isoformat(), hashlib.sha256(user.encode()).hexdigest(),
            hashlib.sha256(workspace.encode()).hexdigest() if workspace else "",
            str(model)[:128], int(metrics.get("estimated_input_tokens", 0)),
            int(getattr(usage, "prompt_tokens", 0)), int(getattr(usage, "completion_tokens", 0)),
            int(getattr(usage, "cache_creation_tokens", 0)), int(getattr(usage, "cache_read_tokens", 0)),
            int(api_call), int(retries), int(response_cache_hit), int(metrics.get("context_chars_before", 0)),
            int(metrics.get("token_count_api_calls", 0)),
            hashlib.sha256(str(metrics.get("request_key", "")).encode()).hexdigest() if metrics.get("request_key") else "",
            int(metrics.get("context_chars_after", 0)),
            int(metrics.get("retrieved_chunks", 0)), validation_status[:40],
        )
        with self._lock, self._connect() as db:
            db.execute("INSERT INTO optimization_events(created_at,user_key,workspace_key,model,estimated_input_tokens,input_tokens,output_tokens,cache_creation_tokens,cache_read_tokens,api_calls,retries,response_cache_hits,context_chars_before,token_count_api_calls,request_key,context_chars_after,retrieved_chunks,validation_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)

    def summary(self) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM optimization_events ORDER BY id DESC LIMIT 10000")]
        totals = {key: sum(int(row[key]) for row in rows) for key in (
            "estimated_input_tokens", "input_tokens", "output_tokens", "cache_creation_tokens",
            "cache_read_tokens", "api_calls", "retries", "response_cache_hits", "retrieved_chunks",
            "token_count_api_calls", "context_chars_before", "context_chars_after")}
        totals["requests"] = len(rows)
        totals["cache_hit_rate"] = round(totals["response_cache_hits"] / max(1, totals["api_calls"] + totals["response_cache_hits"]), 4)
        totals["local_validation_results"] = {status: sum(1 for row in rows if row["validation_status"] == status) for status in ("passed", "failed", "not_run", "valid_json", "provider_error")}
        totals["latest"] = [{key: row[key] for key in ("created_at", "model", "estimated_input_tokens", "input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens", "api_calls", "retries", "response_cache_hits", "retrieved_chunks", "validation_status")} for row in rows[:20]]
        return totals

    @staticmethod
    def scope_cache_key(cache_key: str, *, workspace_id: str | None, user_key: str | None) -> str:
        scope = "\0".join((cache_key, user_key or "local-default", workspace_id or ""))
        return hashlib.sha256(scope.encode("utf-8")).hexdigest()

    def response_cache_key(self, messages: list[dict[str, Any]], *, profile: str,
                           model_id: str, workspace_id: str | None = None,
                           user_key: str | None = None, has_tools: bool = False,
                           response_format: dict[str, Any] | None = None,
                           tool_choice: dict[str, Any] | str | None = None,
                           max_tokens: int | None = None) -> str | None:
        """Key only read-only explanations; project answers track current file hashes."""
        if not user_key or has_tools or not messages or messages[-1].get("role") != "user":
            return None
        prompt = str(messages[-1].get("content", ""))
        plain_prompt = re.sub(r"\n\s*RELEVANT LOCAL CODE.*", "", prompt, flags=re.S).strip()
        lowered = plain_prompt.casefold()
        allowed_prefixes = ("explain", "what does", "how does", "where is", "describe") if workspace_id else ("explain", "what does", "how does", "where is", "describe", "define", "what is")
        if len(plain_prompt) > 500 or not any(lowered.startswith(prefix) for prefix in allowed_prefixes):
            return None
        if re.search(r"\b(create|implement|modify|change|update|fix|debug|error|edit|write|generate|delete|refactor|test)\b", lowered):
            return None
        file_hashes: list[tuple[str, str]] = []
        if workspace_id:
            if self.workspace_service is None:
                return None
            paths = sorted(set(re.findall(r"(?m)^FILE:\s*([^:\r\n]+):\d+(?:-\d+)?", prompt)))
            if not paths:
                return None
            for relative in paths:
                try:
                    content, _ = self.workspace_service.read_file(workspace_id, relative)
                except Exception:
                    return None
                file_hashes.append((relative.replace("\\", "/"), hashlib.sha256(content.encode("utf-8")).hexdigest()))
        payload = json.dumps({
            "cache_key_version": 2,
            "messages": messages, "profile": profile, "model": model_id,
            "workspace": workspace_id or "", "user": user_key or "local-default",
            "files": file_hashes, "response_format": response_format,
            "tool_choice": tool_choice, "max_tokens": max_tokens,
        }, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get_response(self, key: str) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM optimization_response_cache WHERE expires_at <= ?", (now,))
            row = db.execute("SELECT content,model,usage_json FROM optimization_response_cache WHERE cache_key=? AND expires_at>?", (key, now)).fetchone()
        if not row:
            return None
        try:
            return {"content": row["content"], "model": row["model"], "usage": json.loads(row["usage_json"])}
        except (TypeError, json.JSONDecodeError):
            return None

    def put_response(self, key: str, *, content: str, model: str, usage: Any, ttl_seconds: int = 300) -> None:
        expires = (datetime.now(timezone.utc).timestamp() + max(1, ttl_seconds))
        expires_at = datetime.fromtimestamp(expires, timezone.utc).isoformat()
        usage_data = usage.model_dump() if hasattr(usage, "model_dump") else {}
        with self._lock, self._connect() as db:
            db.execute("INSERT INTO optimization_response_cache(cache_key,expires_at,content,model,usage_json) VALUES(?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET expires_at=excluded.expires_at,content=excluded.content,model=excluded.model,usage_json=excluded.usage_json", (key, expires_at, content, model, json.dumps(usage_data)))

    def mark_validation(self, workspace_id: str | None, status: str, request_key: str | None = None) -> None:
        workspace_key = hashlib.sha256(str(workspace_id or "").encode()).hexdigest() if workspace_id else ""
        with self._lock, self._connect() as db:
            if request_key:
                key = hashlib.sha256(request_key.encode()).hexdigest()
                row = db.execute("SELECT id FROM optimization_events WHERE workspace_key=? AND request_key=? ORDER BY id DESC LIMIT 1", (workspace_key, key)).fetchone()
            else:
                row = db.execute("SELECT id FROM optimization_events WHERE workspace_key=? ORDER BY id DESC LIMIT 1", (workspace_key,)).fetchone()
            if row:
                db.execute("UPDATE optimization_events SET validation_status=? WHERE id=?", (status[:40], row["id"]))
