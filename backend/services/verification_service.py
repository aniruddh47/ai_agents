"""Select project-configured, approval-gated checks after agent changes apply."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from backend.agents.development.schemas import AgentCommand
from backend.services.agent_command_service import AgentCommandService
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class VerificationService:
    """Detect checks from existing project configuration; never install dependencies."""

    def __init__(self, workspace: WorkspaceService, commands: AgentCommandService):
        self.workspace = workspace
        self.commands = commands

    def plan(self, workspace_id: str, changed_paths: list[str]) -> list[dict[str, Any]]:
        files = {item.path for item in self.workspace.list_files(workspace_id) if item.kind == "file"}
        extensions = {Path(path).suffix.lower() for path in changed_paths}
        checks: list[dict[str, Any]] = []

        python_changed = bool(extensions & {".py"})
        has_python_tests = any(
            path.casefold().startswith(("tests/", "test/")) and path.casefold().endswith(".py")
            or Path(path).name.casefold().startswith("test_") and path.casefold().endswith(".py")
            for path in files
        )
        if python_changed and has_python_tests:
            python = self._python_executable(self.workspace.root_for(workspace_id))
            checks.append(self._check(workspace_id, "Python tests", [python, "-m", "pytest", "-q"]))
        if python_changed:
            root = self.workspace.root_for(workspace_id)
            ruff = shutil.which("ruff")
            if not ruff:
                for candidate in (".venv/Scripts/ruff.exe", ".venv/bin/ruff", "venv/Scripts/ruff.exe", "venv/bin/ruff"):
                    if (root / candidate).is_file():
                        ruff = candidate
                        break
            python_paths = [path for path in changed_paths if Path(path).suffix.lower() == ".py"]
            if ruff and python_paths:
                # Commands are queued through AgentService's explicit approval flow;
                # verification never runs project code on its own.
                checks.append(self._check(workspace_id, "Ruff", [ruff, "check", *python_paths]))

        package_dirs = self._package_directories(files)
        frontend_changed = bool(extensions & {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".css", ".html"})
        if frontend_changed:
            changed = set(changed_paths)
            ordered = sorted(package_dirs, key=lambda directory: (not any(path.startswith(directory + "/") for path in changed), len(directory)))
            for directory in ordered:
                package_path = f"{directory}/package.json" if directory else "package.json"
                try:
                    raw, _ = self.workspace.read_file(workspace_id, package_path)
                    package = json.loads(raw)
                except (WorkspaceError, OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                scripts = package.get("scripts", {}) if isinstance(package, dict) else {}
                if not isinstance(scripts, dict):
                    continue
                rel_changed = [path for path in changed_paths if not directory or path.startswith(directory + "/")]
                rel_exts = {Path(path).suffix.lower() for path in rel_changed}
                manager = self._package_manager(files, directory)
                selected_scripts: list[str] = []
                if rel_exts & {".ts", ".tsx"} and "typecheck" in scripts:
                    selected_scripts.append("typecheck")
                has_test_files = any(
                    (not directory or path.startswith(directory + "/"))
                    and ("test" in Path(path).name.casefold() or "spec" in Path(path).name.casefold())
                    for path in files
                )
                if "test" in scripts and has_test_files:
                    selected_scripts.append("test")
                if "lint" in scripts:
                    selected_scripts.append("lint")
                if "format:check" in scripts:
                    selected_scripts.append("format:check")
                if "build" in scripts and rel_exts & {".ts", ".tsx", ".js", ".jsx", ".css", ".html"}:
                    selected_scripts.append("build")
                for script in dict.fromkeys(selected_scripts):
                    command = self._script_command(manager, script)
                    checks.append(self._check(workspace_id, f"{Path(directory).name or package.get('name', 'Node')} {script}", command, cwd=directory))
                # Use the closest package manifest for a change; avoid running sibling packages.
                if rel_changed and selected_scripts:
                    break

        return checks

    def _check(self, workspace_id: str, name: str, command: list[str], *, cwd: str = "") -> dict[str, Any]:
        return {"name": name, "command": self.commands.validate(workspace_id, command, timeout_seconds=60, cwd=cwd)}

    @staticmethod
    def _package_directories(files: set[str]) -> list[str]:
        return sorted(
            (path[:-len("/package.json")] if path.endswith("/package.json") else "" for path in files if path == "package.json" or path.endswith("/package.json")),
            key=lambda item: (item.count("/"), item),
        )

    @staticmethod
    def _package_manager(files: set[str], directory: str) -> str:
        suffix = f"{directory}/" if directory else ""
        names = {Path(path).name for path in files if path.startswith(suffix)}
        if "pnpm-lock.yaml" in names:
            return "pnpm"
        if "yarn.lock" in names:
            return "yarn"
        if "bun.lock" in names or "bun.lockb" in names:
            return "bun"
        return "npm"

    @staticmethod
    def _script_command(manager: str, script: str) -> list[str]:
        return [manager, "run", script]

    @staticmethod
    def _python_executable(root: Path) -> str:
        # Prefer an existing project virtual environment; never create one or install packages.
        for candidate in (".venv/Scripts/python.exe", ".venv/bin/python", "venv/Scripts/python.exe", "venv/bin/python"):
            if (root / candidate).is_file():
                return candidate
        return "python"
