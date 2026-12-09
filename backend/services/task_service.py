"""Workspace task discovery for user-selected Mantis run tasks."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

from backend.services.workspace_service import WorkspaceError, WorkspaceService


class TaskService:
    allowed_commands = {"python", "python3", "py", "pytest", "node", "npm", "npx", "uvicorn", "ruff", "tsc", "git"}

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    def _configured(self, root: Path) -> list[dict[str, Any]]:
        path = root / ".mantis" / "tasks.json"
        if not path.is_file():
            return []
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WorkspaceError(f"Invalid .mantis/tasks.json: {exc}", code="invalid_tasks") from exc
        tasks = document.get("tasks", []) if isinstance(document, dict) else []
        if not isinstance(tasks, list):
            raise WorkspaceError(".mantis/tasks.json must contain a tasks array", code="invalid_tasks")
        output = []
        for item in tasks:
            if not isinstance(item, dict) or not isinstance(item.get("label"), str):
                continue
            command = item.get("command")
            args = item.get("args", [])
            tokens = shlex.split(command, posix=False) if isinstance(command, str) else []
            if isinstance(args, list):
                tokens.extend(str(arg) for arg in args)
            if tokens and Path(tokens[0]).name.lower() not in self.allowed_commands:
                continue
            output.append({"label": item["label"], "command": tokens, "source": ".mantis/tasks.json", "problem_matcher": item.get("problemMatcher")})
        return output

    def list(self, workspace_id: str) -> list[dict[str, Any]]:
        root = self.workspace_service.root_for(workspace_id)
        tasks = self._configured(root)
        package = root / "package.json"
        if package.is_file():
            try:
                scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                scripts = {}
            if isinstance(scripts, dict):
                for name, command in scripts.items():
                    tasks.append({"label": f"npm: {name}", "command": ["npm", "run", str(name)], "source": "package.json", "problem_matcher": None, "detail": str(command)})
        if (root / "tests").is_dir() or (root / "pytest.ini").is_file() or (root / "pyproject.toml").is_file():
            tasks.append({"label": "pytest", "command": ["python", "-m", "pytest", "-q"], "source": "auto-detected", "problem_matcher": "pytest"})
        if (root / "package.json").is_file():
            tasks.append({"label": "npm: build", "command": ["npm", "run", "build"], "source": "auto-detected", "problem_matcher": "tsc"})
        unique: dict[str, dict[str, Any]] = {}
        for task in tasks:
            unique.setdefault(task["label"], task)
        return list(unique.values())
