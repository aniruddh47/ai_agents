"""Validated repository inspection tools used by Agent Mode."""

from __future__ import annotations

import json
import re

from backend.services.workspace_service import WorkspaceService


class RepositoryTools:
    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    def list_files(self, workspace_id: str) -> dict[str, object]:
        return {"tool": "list_files", "files": [item.model_dump() for item in self.workspace_service.list_files(workspace_id)]}

    def read_file(self, workspace_id: str, path: str) -> dict[str, object]:
        content, size = self.workspace_service.read_file(workspace_id, path)
        return {"tool": "read_file", "path": path, "content": content, "size": size}

    def search_code(self, workspace_id: str, query: str) -> dict[str, object]:
        from backend.agents.development.schemas import SearchRequest

        results = self.workspace_service.search(workspace_id, SearchRequest(query=query, max_results=100))
        return {"tool": "search_code", "query": query, "results": [result.model_dump() for result in results]}

    def inspect_repository(self, workspace_id: str) -> dict[str, object]:
        files = self.workspace_service.list_files(workspace_id)
        extensions: dict[str, int] = {}
        for item in files:
            if item.kind == "file":
                extension = item.path.rsplit(".", 1)[-1].lower() if "." in item.path else "other"
                extensions[extension] = extensions.get(extension, 0) + 1
        return {"tool": "inspect_repository", "file_count": len(files), "extensions": extensions}

    def get_dependencies(self, workspace_id: str) -> dict[str, object]:
        dependencies: dict[str, object] = {}
        for path in ("requirements.txt", "package.json", "pyproject.toml"):
            try:
                content, _ = self.workspace_service.read_file(workspace_id, path)
            except Exception:
                continue
            if path == "package.json":
                try:
                    package = json.loads(content)
                    dependencies[path] = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
                except json.JSONDecodeError:
                    dependencies[path] = "invalid JSON"
            else:
                dependencies[path] = content[:10_000]
        return {"tool": "get_dependencies", "dependencies": dependencies}
