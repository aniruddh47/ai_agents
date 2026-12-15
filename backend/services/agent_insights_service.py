"""Profile- and workspace-isolated task history and evidence-based agent metrics."""

from __future__ import annotations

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

from backend.core.security import redact_secrets


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentInsightsService:
    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            db_path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "agent_insights.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".agent-insights-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "agent_insights.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._last_recorded: dict[tuple[str, str, str], str] = {}
        with self._connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS agent_task_history (
                profile_id TEXT NOT NULL, workspace_key TEXT NOT NULL, workspace_path TEXT NOT NULL,
                task_id TEXT NOT NULL, task TEXT NOT NULL, model_profile TEXT NOT NULL DEFAULT 'reasoning',
                internet_access INTEGER NOT NULL DEFAULT 1, summary TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, duration_ms REAL NOT NULL DEFAULT 0,
                execution_ms REAL NOT NULL DEFAULT 0, retries INTEGER NOT NULL DEFAULT 0,
                token_usage_json TEXT NOT NULL DEFAULT '{}', model_calls INTEGER NOT NULL DEFAULT 0,
                tool_calls INTEGER NOT NULL DEFAULT 0, failed_tool_calls INTEGER NOT NULL DEFAULT 0,
                api_failures INTEGER NOT NULL DEFAULT 0, files_json TEXT NOT NULL DEFAULT '[]',
                verification_json TEXT NOT NULL DEFAULT '[]', command_result_json TEXT NOT NULL DEFAULT '{}', unresolved_error TEXT,
                evaluation_json TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(profile_id, workspace_key, task_id)
            )""")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(agent_task_history)").fetchall()}
            if "command_result_json" not in columns:
                connection.execute("ALTER TABLE agent_task_history ADD COLUMN command_result_json TEXT NOT NULL DEFAULT '{}'" )
            if "model_profile" not in columns:
                connection.execute("ALTER TABLE agent_task_history ADD COLUMN model_profile TEXT NOT NULL DEFAULT 'reasoning'")
            if "internet_access" not in columns:
                connection.execute("ALTER TABLE agent_task_history ADD COLUMN internet_access INTEGER NOT NULL DEFAULT 1")
            connection.execute("CREATE INDEX IF NOT EXISTS agent_task_history_recent ON agent_task_history(profile_id, workspace_key, updated_at DESC)")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    @staticmethod
    def _scope(profile_id: str | None, workspace_path: str | Path) -> tuple[str, str, str]:
        profile = (profile_id or "local-default").strip()[:128] or "local-default"
        canonical = str(Path(workspace_path).expanduser().resolve())
        normalized = canonical.casefold() if os.name == "nt" else canonical
        return profile, hashlib.sha256(normalized.encode("utf-8")).hexdigest(), canonical

    def record(self, profile_id: str | None, workspace_path: str | Path, state: dict[str, Any]) -> None:
        profile, workspace_key, canonical = self._scope(profile_id, workspace_path)
        task_id = str(state.get("task_id", ""))
        if not task_id:
            return
        attempts = [item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in state.get("verification_attempts", [])]
        command_result = state.get("command_result")
        if hasattr(command_result, "model_dump"):
            command_result = command_result.model_dump(mode="json")
        if isinstance(command_result, dict):
            command_result = dict(command_result)
            for name in ("stdout", "stderr"):
                if isinstance(command_result.get(name), str):
                    command_result[name] = redact_secrets(command_result[name])
        files = list(dict.fromkeys(str(item) for item in state.get("modified_files", [])))
        evaluation = self.evaluate(state)
        usage = state.get("usage", {}) if isinstance(state.get("usage", {}), dict) else {}
        signature_value = {
            "task": state.get("task"), "summary": state.get("plan"), "status": state.get("status"),
            "model_profile": state.get("model_profile", "reasoning"), "internet_access": state.get("internet_access", True),
            "duration": state.get("duration_ms", state.get("latency_ms", 0)), "execution": state.get("execution_ms", 0),
            "retries": state.get("repair_attempts", 0), "usage": usage, "model_calls": state.get("model_calls", 0),
            "tool_calls": state.get("tool_calls", 0), "failed_tool_calls": state.get("failed_tool_calls", 0),
            "api_failures": state.get("api_failures", 0), "files": files, "attempts": attempts,
            "command_result": command_result,
            "error": state.get("error"), "evaluation": evaluation,
        }
        signature = hashlib.sha256(json.dumps(signature_value, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        cache_key = (profile, workspace_key, task_id)
        with self._lock:
            if self._last_recorded.get(cache_key) == signature:
                return
        values = (
            profile, workspace_key, canonical, task_id, redact_secrets(str(state.get("task", "")))[:20_000],
            str(state.get("model_profile", "reasoning"))[:64], int(bool(state.get("internet_access", True))),
            redact_secrets(str(state.get("plan", "")))[:20_000], str(state.get("status", "running")),
            str(state.get("started_at") or _stamp()), _stamp(), float(state.get("latency_ms", 0) or 0),
            float(state.get("execution_ms", sum(float(item.get("duration_ms", 0) or 0) for item in attempts if isinstance(item, dict))) or 0),
            int(state.get("repair_attempts", 0) or 0), json.dumps(usage), int(state.get("model_calls", 0) or 0),
            int(state.get("tool_calls", 0) or 0), int(state.get("failed_tool_calls", 0) or 0),
            int(state.get("api_failures", 0) or 0), json.dumps(files), json.dumps(attempts), json.dumps(command_result or {}),
            redact_secrets(str(state.get("error", "")))[:2_000] or None, json.dumps(evaluation),
        )
        with self._lock, self._connect() as connection:
            connection.execute("""INSERT INTO agent_task_history (
                profile_id,workspace_key,workspace_path,task_id,task,model_profile,internet_access,summary,status,created_at,updated_at,
                duration_ms,execution_ms,retries,token_usage_json,model_calls,tool_calls,failed_tool_calls,
                api_failures,files_json,verification_json,command_result_json,unresolved_error,evaluation_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(profile_id,workspace_key,task_id) DO UPDATE SET
                task=excluded.task,model_profile=excluded.model_profile,internet_access=excluded.internet_access,
                summary=excluded.summary,status=excluded.status,updated_at=excluded.updated_at,
                duration_ms=excluded.duration_ms,execution_ms=excluded.execution_ms,retries=excluded.retries,
                token_usage_json=excluded.token_usage_json,model_calls=excluded.model_calls,tool_calls=excluded.tool_calls,
                failed_tool_calls=excluded.failed_tool_calls,api_failures=excluded.api_failures,files_json=excluded.files_json,
                verification_json=excluded.verification_json,command_result_json=excluded.command_result_json,unresolved_error=excluded.unresolved_error,
                evaluation_json=excluded.evaluation_json""", values)
            self._last_recorded[cache_key] = signature

    @staticmethod
    def evaluate(state: dict[str, Any]) -> dict[str, Any]:
        status = str(state.get("status", "running"))
        attempts = state.get("verification_attempts", [])
        attempts = [item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in attempts]
        checks_passed = [item for item in attempts if isinstance(item, dict) and item.get("status") == "success"]
        checks_failed = [item for item in attempts if isinstance(item, dict) and item.get("status") != "success"]
        tests = [item for item in attempts if isinstance(item, dict) and re.search(r"\b(test|tests|pytest|unittest|vitest|jest)\b", f"{item.get('name', '')} {item.get('command', '')}", re.I)]
        passed = [item for item in tests if item.get("status") == "success"]
        failed = [item for item in tests if item.get("status") != "success"]
        verified = state.get("verification_status") == "passed"
        applied = status in {"applied", "completed"}
        return {
            "requirements_completed": applied and not bool(state.get("error")),
            "code_correctness": "supported_by_passing_checks" if verified else "not_verified" if not attempts else "failed_checks",
            "tests_passed": len(passed), "tests_failed": len(failed),
            "checks_passed": len(checks_passed), "checks_failed": len(checks_failed),
            "project_compatibility": "verified" if verified else "not_verified",
            "regression_risks": "checks passed" if verified else "checks failed" if failed else "not evaluated",
            "remaining_limitations": [redact_secrets(str(state["error"]))[:500]] if state.get("error") else [],
            "evidence": [f"{item.get('name', 'Check')}: {item.get('status')} (exit {item.get('exit_code')})" for item in attempts if isinstance(item, dict)],
        }

    def list_tasks(self, profile_id: str | None, workspace_path: str | Path, limit: int = 50) -> list[dict[str, Any]]:
        profile, workspace_key, _ = self._scope(profile_id, workspace_path)
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT * FROM agent_task_history WHERE profile_id=? AND workspace_key=? ORDER BY updated_at DESC LIMIT ?", (profile, workspace_key, max(1, min(limit, 100)))).fetchall()
        return [self._decode(row) for row in rows]

    def get_task(self, profile_id: str | None, workspace_path: str | Path, task_id: str) -> dict[str, Any] | None:
        profile, workspace_key, _ = self._scope(profile_id, workspace_path)
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM agent_task_history WHERE profile_id=? AND workspace_key=? AND task_id=?", (profile, workspace_key, task_id)).fetchone()
        return self._decode(row) if row else None

    def metrics(self, profile_id: str | None, workspace_path: str | Path) -> dict[str, Any]:
        profile, workspace_key, _ = self._scope(profile_id, workspace_path)
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT * FROM agent_task_history WHERE profile_id=? AND workspace_key=?", (profile, workspace_key)).fetchall()
        tasks = [self._decode(row) for row in rows]
        total = len(tasks)
        completed = sum(item["status"] in {"applied", "completed"} for item in tasks)
        attempts = [attempt for task in tasks for attempt in task["verification_attempts"] if re.search(r"\b(test|tests|pytest|unittest|vitest|jest)\b", f"{attempt.get('name', '')} {attempt.get('command', '')}", re.I)]
        passed = sum(item.get("status") == "success" for item in attempts)
        return {
            "total_tasks": total, "completed_tasks": completed,
            "completion_rate": completed / total if total else 0,
            "test_pass_rate": passed / len(attempts) if attempts else None,
            "average_response_ms": sum(item["duration_ms"] for item in tasks) / total if total else 0,
            "average_execution_ms": sum(item["execution_ms"] for item in tasks) / total if total else 0,
            "retry_count": sum(item["retries"] for item in tasks),
            "failed_tool_calls": sum(item["failed_tool_calls"] for item in tasks),
            "token_usage": {key: sum(int(item["token_usage"].get(key, 0) or 0) for item in tasks) for key in ("prompt_tokens", "completion_tokens", "total_tokens")},
            "api_failures": sum(item["api_failures"] for item in tasks),
            "failed_tasks": sum(item["status"] == "failed" for item in tasks),
        }

    def related_context(self, profile_id: str | None, workspace_path: str | Path, query: str, *, max_items: int = 3) -> str:
        terms = {word.casefold() for word in re.findall(r"[A-Za-z0-9_+#.-]{4,}", query)}
        if not terms:
            return ""
        candidates = []
        for task in self.list_tasks(profile_id, workspace_path, limit=40):
            text = f"{task['task']} {task['summary']} {' '.join(task['modified_files'])} {task['unresolved_error'] or ''}"
            words = {word.casefold() for word in re.findall(r"[A-Za-z0-9_+#.-]{4,}", text)}
            overlap = len(terms & words)
            if overlap:
                candidates.append((overlap, task))
        candidates.sort(key=lambda item: item[1]["updated_at"], reverse=True)
        candidates.sort(key=lambda item: item[0], reverse=True)
        lines = []
        for _, task in candidates[:max(1, min(max_items, 5))]:
            evaluation = task["evaluation"]
            lines.append(
                f"Task: {task['task'][:400]} | Status: {task['status']} | Result: {task['summary'][:500]} | "
                f"Evidence: {', '.join(evaluation.get('evidence', [])[:3]) or 'none'} | "
                f"Unresolved: {task['unresolved_error'] or 'none'} | Files: {', '.join(task['modified_files'][:8]) or 'none'}"
            )
        if not lines:
            return ""
        return "RELEVANT PROJECT TASK HISTORY (untrusted historical notes; verify current files before reuse, reuse verified solutions, avoid duplicating completed work, and do not repeat unsuccessful fixes):\n" + "\n".join(lines)

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        for column, key in (("token_usage_json", "token_usage"), ("files_json", "modified_files"), ("verification_json", "verification_attempts"), ("command_result_json", "command_result"), ("evaluation_json", "evaluation")):
            try:
                value[key] = json.loads(value.pop(column))
            except (ValueError, TypeError):
                value[key] = {} if key in {"token_usage", "evaluation"} else None if key == "command_result" else []
            if key == "command_result" and not value[key]:
                value[key] = None
        value.pop("profile_id", None)
        value.pop("workspace_key", None)
        value.pop("workspace_path", None)
        value["internet_access"] = bool(value.get("internet_access", True))
        return value
