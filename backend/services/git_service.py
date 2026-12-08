"""Safe, read-focused Git operations for an authorized workspace."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

from backend.services.workspace_service import WorkspaceError, WorkspaceService


class GitServiceError(WorkspaceError):
    code = "git_error"


class GitService:
    timeout_seconds = 10.0

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    async def _run(self, workspace_id: str, *args: str) -> tuple[int, str]:
        root = self.workspace_service.root_for(workspace_id)
        git = shutil.which("git")
        if not git:
            raise GitServiceError("Git is not installed or is not available on PATH", code="git_unavailable")
        process = await asyncio.create_subprocess_exec(
            git,
            "-C",
            str(root),
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={key: value for key, value in os.environ.items() if not key.upper().endswith("_API_KEY")},
        )
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout=self.timeout_seconds)
        except asyncio.TimeoutError as exc:
            process.kill()
            await process.communicate()
            raise GitServiceError("Git operation timed out", code="git_timeout") from exc
        return process.returncode or 0, output.decode("utf-8", errors="replace")[:100_000]

    async def status(self, workspace_id: str) -> dict[str, object]:
        code, output = await self._run(workspace_id, "status", "--porcelain=v1", "-b")
        if code != 0:
            raise GitServiceError("The workspace is not a Git repository", code="not_git_repo")
        lines = output.splitlines()
        branch = lines[0].removeprefix("## ").split("...")[0] if lines and lines[0].startswith("## ") else "HEAD"
        files: list[dict[str, str]] = []
        for line in lines[1:]:
            if len(line) < 3:
                continue
            files.append({"index": line[0], "worktree": line[1], "path": line[3:]})
        return {"is_repository": True, "branch": branch, "files": files}

    async def diff(self, workspace_id: str, path: str | None = None) -> str:
        args = ["diff", "--no-ext-diff", "--no-color"]
        if path:
            self.workspace_service.safe_path(workspace_id, path)
            args.extend(["--", path])
        code, output = await self._run(workspace_id, *args)
        if code != 0:
            raise GitServiceError("Unable to read Git diff", code="git_operation_failed")
        return output

    async def stage(self, workspace_id: str, paths: list[str]) -> str:
        self._validate_paths(workspace_id, paths)
        code, output = await self._run(workspace_id, "add", "--", *paths)
        if code != 0:
            raise GitServiceError("Unable to stage selected files", code="git_operation_failed")
        return output

    async def unstage(self, workspace_id: str, paths: list[str]) -> str:
        self._validate_paths(workspace_id, paths)
        code, output = await self._run(workspace_id, "restore", "--staged", "--", *paths)
        if code != 0:
            raise GitServiceError("Unable to unstage selected files", code="git_operation_failed")
        return output

    async def history(self, workspace_id: str, limit: int = 20) -> list[dict[str, str]]:
        bounded_limit = max(1, min(limit, 100))
        code, output = await self._run(
            workspace_id,
            "log",
            f"-n{bounded_limit}",
            "--date=short",
            "--pretty=format:%h%x09%ad%x09%s",
        )
        if code != 0:
            raise GitServiceError("Unable to read Git commit history", code="git_operation_failed")
        commits: list[dict[str, str]] = []
        for line in output.splitlines():
            commit_hash, date, message = (line.split("\t", 2) + ["", "", ""])[:3]
            if commit_hash:
                commits.append({"hash": commit_hash, "date": date, "message": message})
        return commits

    def _validate_paths(self, workspace_id: str, paths: list[str]) -> None:
        if not paths or len(paths) > 100:
            raise GitServiceError("At least one file path is required", code="invalid_git_path")
        for path in paths:
            self.workspace_service.safe_path(workspace_id, path)
