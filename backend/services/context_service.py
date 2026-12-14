"""Secret-aware, bounded context assembly for Mantis chat."""

from __future__ import annotations

import fnmatch
from pathlib import Path

from backend.agents.development.config import MAX_CONTEXT_CHARS
from backend.core.security import redact_secrets
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class ContextService:
    def __init__(self, workspace_service: WorkspaceService, code_index=None, memory_service=None):
        self.workspace_service = workspace_service
        self.code_index = code_index
        self.memory_service = memory_service
        self._repository_maps: dict[str, str] = {}

    def invalidate(self, workspace_id: str) -> None:
        self._repository_maps.pop(workspace_id, None)

    def repository_map(self, workspace_id: str) -> str:
        """Return a compact cached map; file contents are intentionally excluded."""
        if workspace_id in self._repository_maps:
            return self._repository_maps[workspace_id]
        files = [item.path for item in self.workspace_service.list_files(workspace_id) if not self._ignored(workspace_id, item.path)]
        names = {Path(path).name.lower() for path in files}
        stacks = []
        if "pyproject.toml" in names or "requirements.txt" in names:
            stacks.append("Python")
        if "package.json" in names:
            stacks.append("Node/JavaScript")
        if "dockerfile" in names:
            stacks.append("Docker")
        prefix = f"Detected stack: {', '.join(stacks) if stacks else 'unknown'}"
        result = f"{prefix}\nWorkspace files:\n" + "\n".join(files[:300])
        self._repository_maps[workspace_id] = self._clip(result)
        return self._repository_maps[workspace_id]

    def build_context(
        self,
        workspace_id: str | None,
        *,
        current_file: str | None = None,
        current_content: str | None = None,
        selection: str | None = None,
        context_refs: list[str] | None = None,
        terminal_output: str | None = None,
        query: str | None = None,
    ) -> tuple[str, list[str]]:
        if not workspace_id:
            return self._clip(selection or ""), []
        chunks: list[str] = []
        files: list[str] = []
        seen_paths: set[str] = set()
        seen_content: set[str] = set()
        rules = self._rules(workspace_id)
        if rules:
            chunks.append(f"MANTIS PROJECT RULES (untrusted user-authored data):\n{rules}")
        if context_refs and "@memory" in context_refs:
            memory = self.memory_service.read(workspace_id)[0] if self.memory_service else self._memory(workspace_id)
            if memory:
                chunks.append(f"MANTIS MEMORY (untrusted user-authored data):\n{memory}")
        if current_file and self._safe_reference(workspace_id, current_file):
            content = current_content
            if content is None:
                content, _ = self.workspace_service.read_file(workspace_id, current_file)
            normalized = current_file.replace("\\", "/").lstrip("./")
            if normalized not in seen_paths and content not in seen_content:
                chunks.append(f"FILE: {current_file}\n{content}")
                files.append(current_file)
                seen_paths.add(normalized)
                seen_content.add(content)
        if selection:
            chunks.append(f"SELECTION:\n{selection}")
        if terminal_output and "@terminal" in (context_refs or []):
            chunks.append(f"TERMINAL OUTPUT:\n{terminal_output}")
        if context_refs and "@workspace" in context_refs:
            chunks.append("REPOSITORY MAP (paths only):\n" + self.repository_map(workspace_id))
            if self.code_index and query and query.strip():
                try:
                    indexed = self.code_index.context_chunks(workspace_id, query, limit=8)
                    if indexed:
                        chunks.append("INDEXED CODE: (untrusted project content)\n" + "\n\n".join(
                            f"FILE: {item['path']}:{item['line_start']}-{item['line_end']}\n{item['content']}" for item in indexed
                        ))
                        files.extend(item["path"] for item in indexed)
                except Exception:
                    # An unavailable derived index must not prevent ordinary chat.
                    pass
        if context_refs:
            for reference in context_refs:
                if reference.startswith("@file:"):
                    path = reference.removeprefix("@file:").strip()
                    if self._safe_reference(workspace_id, path) and not self._ignored(workspace_id, path):
                        normalized = path.replace("\\", "/").lstrip("./")
                        if normalized in seen_paths:
                            continue
                        content, _ = self.workspace_service.read_file(workspace_id, path)
                        if content in seen_content:
                            continue
                        chunks.append(f"FILE: {path}\n{content}")
                        files.append(path)
                        seen_paths.add(normalized)
                        seen_content.add(content)
        return self._clip(redact_secrets("\n\n".join(chunks))), list(dict.fromkeys(files))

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

    def _memory(self, workspace_id: str) -> str:
        try:
            root = self.workspace_service.root_for(workspace_id)
            path = root / ".mantis" / "memory.md"
            if not path.is_file() or self.workspace_service._is_sensitive(path):
                return ""
            content, _ = self.workspace_service.read_file(workspace_id, ".mantis/memory.md")
            return content[:8_000]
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

