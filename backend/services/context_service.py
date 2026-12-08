"""Secret-aware, bounded context assembly for Mantis chat."""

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
        selection: str | None = None,
        context_refs: list[str] | None = None,
        terminal_output: str | None = None,
    ) -> tuple[str, list[str]]:
        if not workspace_id:
            return self._clip(selection or ""), []
        chunks: list[str] = []
        files: list[str] = []
        if current_file and self._safe_reference(current_file):
            content, _ = self.workspace_service.read_file(workspace_id, current_file)
            chunks.append(f"FILE: {current_file}\n{content}")
            files.append(current_file)
        if selection:
            chunks.append(f"SELECTION:\n{selection}")
        if terminal_output and "@terminal" in (context_refs or []):
            chunks.append(f"TERMINAL OUTPUT:\n{terminal_output}")
        if context_refs and "@workspace" in context_refs:
            listing = self.workspace_service.list_files(workspace_id)
            chunks.append("WORKSPACE FILES:\n" + "\n".join(item.path for item in listing[:300]))
        if context_refs:
            for reference in context_refs:
                if reference.startswith("@file:"):
                    path = reference.removeprefix("@file:").strip()
                    if self._safe_reference(path):
                        content, _ = self.workspace_service.read_file(workspace_id, path)
                        chunks.append(f"FILE: {path}\n{content}")
                        files.append(path)
        return self._clip("\n\n".join(chunks)), list(dict.fromkeys(files))

    @staticmethod
    def _safe_reference(path: str) -> bool:
        normalized = path.replace("\\", "/")
        return not (
            not normalized
            or normalized.startswith("/")
            or normalized.startswith("../")
            or "/.env" in f"/{normalized}"
            or normalized.endswith((".pem", ".key"))
        )

    @staticmethod
    def _clip(value: str) -> str:
        return value[:MAX_CONTEXT_CHARS]

