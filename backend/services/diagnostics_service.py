"""Redacted local diagnostics log for the Mantis Help panel."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from backend.core.security import redact_secrets


class DiagnosticsService:

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "Mantis" / "diagnostics.log"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except (OSError, PermissionError):
            self.path = Path(tempfile.gettempdir()) / "Mantis" / "diagnostics.log"
            self.path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def redact(cls, value: str) -> str:
        return redact_secrets(value, replacement="<redacted>")

    def log(self, level: str, message: str) -> None:
        entry = {"created_at": datetime.now(timezone.utc).isoformat(), "level": level, "message": self.redact(message)}
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def recent(self, limit: int = 200) -> list[dict]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-limit:]
        except (FileNotFoundError, OSError, UnicodeDecodeError):
            return []
        result: list[dict] = []
        for line in lines:
            try:
                result.append(json.loads(self.redact(line)))
            except json.JSONDecodeError:
                continue
        return result
