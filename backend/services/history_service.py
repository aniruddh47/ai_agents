"""Persistent, local-only saved-file history for Mantis."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from backend.services.workspace_service import WorkspaceError, WorkspaceService


class HistoryService:
    def __init__(self, workspace_service: WorkspaceService, storage_path: str | Path | None = None):
        self.workspace_service = workspace_service
        base = Path(storage_path) if storage_path else Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "Mantis" / "history"
        self.storage_path = base
        try:
            self.storage_path.mkdir(parents=True, exist_ok=True)
        except (OSError, PermissionError):
            self.storage_path = Path(tempfile.gettempdir()) / "Mantis" / "history"
            self.storage_path.mkdir(parents=True, exist_ok=True)

    def _file(self, workspace_id: str) -> Path:
        root = self.workspace_service.root_for(workspace_id)
        key = hashlib.sha256(str(root).encode("utf-8")).hexdigest()
        return self.storage_path / f"{key}.json"

    def _load(self, workspace_id: str) -> list[dict]:
        try:
            return json.loads(self._file(workspace_id).read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, UnicodeDecodeError):
            return []

    def _save(self, workspace_id: str, records: list[dict]) -> None:
        payload = json.dumps(records, ensure_ascii=False)
        candidates = [self.storage_path]
        fallback = Path(tempfile.gettempdir()) / "Mantis" / "history"
        if fallback != self.storage_path:
            candidates.append(fallback)
        last_error: OSError | None = None
        for storage_path in candidates:
            try:
                storage_path.mkdir(parents=True, exist_ok=True)
                path = storage_path / self._file(workspace_id).name if storage_path != self.storage_path else self._file(workspace_id)
                temporary = path.with_suffix(".tmp")
                temporary.write_text(payload, encoding="utf-8")
                temporary.replace(path)
                self.storage_path = storage_path
                return
            except (OSError, PermissionError) as exc:
                last_error = exc
        raise WorkspaceError("Local history storage is unavailable", code="history_unavailable") from last_error

    def record(self, workspace_id: str, relative_path: str, content: str) -> dict:
        path = self.workspace_service.safe_path(workspace_id, relative_path)
        if self.workspace_service._is_sensitive(path):
            raise WorkspaceError("Sensitive files cannot be stored in local history", code="sensitive_file")
        record = {"version_id": uuid.uuid4().hex, "path": relative_path.replace("\\", "/"), "content": content, "hash": hashlib.sha256(content.encode("utf-8")).hexdigest(), "created_at": datetime.now(timezone.utc).isoformat()}
        records = [record, *[item for item in self._load(workspace_id) if item.get("path") != record["path"] or item.get("hash") != record["hash"]]][:200]
        self._save(workspace_id, records)
        return {key: value for key, value in record.items() if key != "content"}

    def list(self, workspace_id: str, relative_path: str | None = None) -> list[dict]:
        records = self._load(workspace_id)
        if relative_path:
            normalized = relative_path.replace("\\", "/")
            records = [item for item in records if item.get("path") == normalized]
        return [{key: value for key, value in item.items() if key != "content"} for item in records]

    def restore(self, workspace_id: str, version_id: str) -> dict:
        record = next((item for item in self._load(workspace_id) if item.get("version_id") == version_id), None)
        if record is None:
            raise WorkspaceError("Local history version was not found", code="history_not_found")
        self.workspace_service.save_file(workspace_id, record["path"], record["content"])
        return {key: value for key, value in record.items() if key != "content"}
