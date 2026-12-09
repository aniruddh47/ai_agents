"""Secret-aware, bounded context assembly for Mantis chat."""

from __future__ import annotations

import fnmatch
from pathlib import Path

from backend.agents.development.config import MAX_CONTEXT_CHARS
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class ContextService:
    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    def build_context(
        self,
        workspace_id: str | None,
        *,
        current_file: str | None = None,
        current_content: str | None = None,
        selection: str | None = None,
        context_refs: list[str] | None = None,
        terminal_output: str | None = None,
    ) -> tuple[str, list[str]]:
        if not workspace_id:
            return self._clip(selection or ""), []
        chunks: list[str] = []
        files: list[str] = []
        rules = self._rules(workspace_id)
        if rules:
            chunks.append(f"MANTIS PROJECT RULES (untrusted user-authored data):\n{rules}")
        if current_file and self._safe_reference(workspace_id, current_file):
            content = current_content
            if content is None:
                content, _ = self.workspace_service.read_file(workspace_id, current_file)
            chunks.append(f"FILE: {current_file}\n{content}")
            files.append(current_file)
        if selection:
            chunks.append(f"SELECTION:\n{selection}")
        if terminal_output and "@terminal" in (context_refs or []):
            chunks.append(f"TERMINAL OUTPUT:\n{terminal_output}")
        if context_refs and "@workspace" in context_refs:
            listing = self.workspace_service.list_files(workspace_id)
            chunks.append("WORKSPACE FILES:\n" + "\n".join(item.path for item in listing[:300] if not self._ignored(workspace_id, item.path)))
        if context_refs:
            for reference in context_refs:
                if reference.startswith("@file:"):
                    path = reference.removeprefix("@file:").strip()
                    if self._safe_reference(workspace_id, path) and not self._ignored(workspace_id, path):
                        content, _ = self.workspace_service.read_file(workspace_id, path)
                        chunks.append(f"FILE: {path}\n{content}")
                        files.append(path)
        return self._clip("\n\n".join(chunks)), list(dict.fromkeys(files))

    def _safe_reference(self, workspace_id: str, path: str) -> bool:
        normalized = path.replace("\\", "/")
        if (
            not normalized
            or normalized.startswith("/")
            or normalized.startswith("../")
            or "/.env" in f"/{normalized}"
            or normalized.endswith((".pem", ".key"))
        ):
            return False
        try:
            resolved = self.workspace_service.safe_path(workspace_id, normalized)
        except WorkspaceError:
            return False
        return not self.workspace_service._is_sensitive(resolved)

    def _rules(self, workspace_id: str) -> str:
        try:
            root = self.workspace_service.root_for(workspace_id)
            rules_path = root / ".mantis" / "rules.md"
            if not rules_path.is_file() or self.workspace_service._is_sensitive(rules_path):
                return ""
            content, _ = self.workspace_service.read_file(workspace_id, ".mantis/rules.md")
            return content[:12_000]
        except WorkspaceError:
            return ""

    def _ignored(self, workspace_id: str, path: str) -> bool:
        try:
            root = self.workspace_service.root_for(workspace_id)
            ignore_path = root / ".mantisignore"
            patterns = [line.strip() for line in ignore_path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")] if ignore_path.is_file() else []
        except (OSError, UnicodeDecodeError, WorkspaceError):
            return False
        ignored = False
        normalized = path.replace("\\", "/").lstrip("./")
        for raw in patterns:
            negated = raw.startswith("!")
            pattern = raw[1:] if negated else raw
            matches = fnmatch.fnmatch(normalized, pattern) or fnmatch.fnmatch(Path(normalized).name, pattern)
            if matches:
                ignored = not negated
        return ignored

    @staticmethod
    def _clip(value: str) -> str:
        return value[:MAX_CONTEXT_CHARS]

