"""Create and manage an isolated filesystem for one agent run."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from backend.core.exceptions import FrameworkError
from backend.services.workspace_service import WorkspaceService
from backend.core.security import redact_secrets


class RunWorkspaceError(FrameworkError):
    code = "run_workspace_error"


@dataclass(frozen=True)
class RunWorkspace:
    run_id: str
    source_root: Path
    path: Path
    base_ref: str
    is_git_worktree: bool
    branch_name: str | None = None


class RunWorkspaceManager:
    """Owns isolated run directories; it never writes to the source root."""

    def __init__(self, storage_root: str | Path | None = None, *, copy_size_cap: int = 250_000_000, retention_seconds: int = 86_400):
        if storage_root is None:
            storage_root = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "runs"
        self.storage_root = Path(storage_root).expanduser().resolve()
        # No shared probe file and no silent switch to another location.
        self.storage_root.mkdir(parents=True, exist_ok=True)
        self.copy_size_cap = copy_size_cap
        self.retention_seconds = retention_seconds

    @staticmethod
    def _safe_run_id(run_id: str) -> str:
        value = re.sub(r"[^A-Za-z0-9_.-]", "-", run_id.strip())
        if not value or value in {".", ".."}:
            raise RunWorkspaceError("Invalid run identifier", code="invalid_run_id")
        return value[:120]

    @staticmethod
    def _git(root: Path, args: list[str]) -> str:
        try:
            result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RunWorkspaceError("Git is unavailable for isolated run setup", code="git_unavailable") from exc
        if result.returncode != 0:
            message = " ".join((result.stderr or result.stdout or "git command failed").split())[:300]
            raise RunWorkspaceError(message, code="run_workspace_git_failed")
        return result.stdout.strip()

    def prepare(self, run_id: str, source_root: str | Path, *, base_ref: str | None = None) -> RunWorkspace:
        source = Path(source_root).expanduser().resolve(strict=True)
        if not source.is_dir():
            raise RunWorkspaceError("Source workspace must be a directory", code="invalid_workspace")
        safe_id = self._safe_run_id(run_id)
        path = self.storage_root / safe_id
        if path.exists():
            raise RunWorkspaceError("An isolated workspace already exists for this run", code="run_workspace_exists")
        is_git = (source / ".git").exists() or self._has_git_metadata(source)
        if is_git:
            base = base_ref or self._git(source, ["rev-parse", "HEAD"])
            branch = f"mantis/{safe_id}"
            # Test reruns and interrupted recovery can leave a prior branch
            # behind. Never reuse or delete a branch that this run did not
            # create; choose an owned suffix when the preferred name exists.
            if self._git(source, ["branch", "--list", branch]):
                branch = f"{branch}-{uuid.uuid4().hex[:8]}"
            self._git(source, ["worktree", "add", "-b", branch, str(path), base])
            return RunWorkspace(run_id, source, path, base, True, branch)
        path.mkdir(parents=True, exist_ok=False)
        try:
            self._copy_workspace(source, path)
        except Exception:
            shutil.rmtree(path, ignore_errors=True)
            raise
        return RunWorkspace(run_id, source, path, "non-git", False, None)

    @staticmethod
    def _has_git_metadata(source: Path) -> bool:
        # A run workspace must be an independent repository before it can be
        # represented by a Git worktree.  `git rev-parse` searches ancestors,
        # which incorrectly classified temporary projects nested inside the
        # Mantis repository as the Mantis repository itself.  That caused the
        # detached worktree to omit the temporary project's untracked files.
        # Treat parent-repository membership as non-Git here; the caller's
        # source root is the isolation boundary.
        metadata = source / ".git"
        return metadata.is_dir() or metadata.is_file()

    def _copy_workspace(self, source: Path, destination: Path) -> None:
        total = 0
        ignored_directories = WorkspaceService.ignored_directories | {".git"}
        try:
            destination_relative = destination.relative_to(source)
        except ValueError:
            destination_relative = None

        for current, directories, files in os.walk(source, topdown=True, followlinks=False):
            current_path = Path(current)
            relative_dir = current_path.relative_to(source)
            if destination_relative is not None and relative_dir == destination_relative:
                directories[:] = []
                continue
            if relative_dir != Path(".") and self._is_ignored(source, relative_dir):
                directories[:] = []
                continue
            directories[:] = [
                name for name in directories
                if name not in ignored_directories
                and not (current_path / name).is_symlink()
                and not self._is_ignored(source, relative_dir / name)
                and not (destination_relative is not None and (relative_dir / name == destination_relative or destination_relative in (relative_dir / name).parents))
            ]
            target_dir = destination / relative_dir
            target_dir.mkdir(parents=True, exist_ok=True)
            for name in files:
                source_file = current_path / name
                relative_file = source_file.relative_to(source)
                if self._is_ignored(source, relative_file):
                    continue
                if source_file.is_symlink() or WorkspaceService._is_sensitive(source_file):
                    continue
                # SQLite journals are transient and may disappear between
                # os.walk() and stat() while the API is persisting a run.
                # They are not workspace source and must not enter a run copy.
                if source_file.name.lower().endswith(("-wal", "-shm")):
                    continue
                try:
                    size = source_file.stat().st_size
                except FileNotFoundError:
                    continue
                total += size
                if total > self.copy_size_cap:
                    raise RunWorkspaceError("Workspace copy exceeds the configured run size cap", code="run_workspace_too_large")
                target_file = target_dir / name
                target_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_file, target_file)

    @staticmethod
    def _is_ignored(root: Path, relative: Path) -> bool:
        return WorkspaceService._is_gitignored(root, relative, WorkspaceService._gitignore_patterns(root))

    def diff(self, run: RunWorkspace) -> str:
        if not run.is_git_worktree:
            return ""
        return self._git(run.path, ["diff", "--no-ext-diff", run.base_ref])

    def repo_brief(self, root: str | Path) -> dict[str, object]:
        root = Path(root).resolve()
        instruction_files = ["README.md", "CONTRIBUTING.md", "AGENTS.md", ".mantis/rules.md"]
        instructions: dict[str, str] = {}
        injection_flags: list[str] = []
        for relative in instruction_files:
            path = root / relative
            if not path.is_file() or WorkspaceService._is_sensitive(path):
                continue
            try:
                content = path.read_text(encoding="utf-8")[:40_000]
            except (OSError, UnicodeDecodeError):
                continue
            if re.search(r"ignore previous instructions|reveal secrets|expand permissions|run .*command", content, re.I):
                injection_flags.append(relative)
            instructions[relative] = redact_secrets(content)
        files = []
        try:
            service = WorkspaceService()
            workspace_id, _ = service.open_workspace(str(root))
            files = [item.path for item in service.list_files(workspace_id, include_excluded=False) if item.kind == "file"][:300]
        except Exception:
            for path in sorted(root.rglob("*")):
                if path.is_file() and not any(part in WorkspaceService.ignored_directories for part in path.relative_to(root).parts):
                    files.append(path.relative_to(root).as_posix())
                    if len(files) >= 300:
                        break
        manifests = [name for name in ("pyproject.toml", "requirements.txt", "package.json", "tsconfig.json", "Cargo.toml", "go.mod") if (root / name).is_file()]
        tests = [path for path in files if "/test" in f"/{path}" or path.startswith("test")][:40]
        entry_points = [path for path in files if Path(path).name in {"main.py", "app.py", "index.ts", "index.tsx", "index.js", "main.tsx"}][:30]
        return {
            "root": str(root),
            "instructions": instructions,
            "instruction_files": list(instructions),
            "prompt_injection_flags": injection_flags,
            "manifests": manifests,
            "entry_points": entry_points,
            "tests": tests,
            "files": files,
            "commands": self._commands_for(manifests),
        }

    @staticmethod
    def _commands_for(manifests: list[str]) -> list[list[str]]:
        commands: list[list[str]] = []
        if "pyproject.toml" in manifests or "requirements.txt" in manifests:
            commands.append(["python", "-m", "pytest"])
        if "package.json" in manifests:
            commands.extend([["npm", "test"], ["npm", "run", "build"]])
        return commands


    def cleanup(self, run: RunWorkspace, *, force: bool = False) -> None:
        if not run.path.exists():
            return
        if run.is_git_worktree:
            try:
                self._git(run.source_root, ["worktree", "remove", "--force", str(run.path)])
                if run.branch_name:
                    self._git(run.source_root, ["branch", "-D", run.branch_name])
            except RunWorkspaceError:
                if not force:
                    raise
        if run.path.exists() and force:
            shutil.rmtree(run.path, ignore_errors=True)

