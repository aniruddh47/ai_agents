"""Validated Git operations for an authorized Mantis workspace."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse

from backend.agents.development.schemas import ProposedChange
from backend.services.checkpoint_service import CheckpointService, content_hash
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class GitServiceError(WorkspaceError):
    code = "git_error"


class GitService:
    timeout_seconds = 15.0
    max_output_bytes = 200_000
    _branch_name = re.compile(r"^[A-Za-z0-9._/@-]+$")

    def __init__(self, workspace_service: WorkspaceService, checkpoint_service: CheckpointService | None = None):
        self.workspace_service = workspace_service
        self.checkpoint_service = checkpoint_service

    async def _run(self, workspace_id: str, *args: str) -> tuple[int, str]:
        root = self.workspace_service.root_for(workspace_id)
        git = shutil.which("git")
        if not git:
            raise GitServiceError("Git is not installed or is not available on PATH", code="git_unavailable")
        if any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in args):
            raise GitServiceError("Invalid Git arguments", code="invalid_git_argument")
        env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in {"GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
            and not key.upper().endswith("_TOKEN")
        }
        env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
        # Git normally searches parent directories when the opened workspace
        # is nested inside a repository. Stop at the workspace's parent so a
        # trusted subfolder cannot expose or mutate its containing repository.
        env["GIT_CEILING_DIRECTORIES"] = str(root.parent)
        process = await asyncio.create_subprocess_exec(
            git,
            "-C",
            str(root),
            "--no-pager",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout=self.timeout_seconds)
        except asyncio.TimeoutError as exc:
            if os.name == "nt":
                await asyncio.to_thread(subprocess_taskkill, process.pid)
            else:
                process.kill()
            await process.communicate()
            raise GitServiceError("Git operation timed out", code="git_timeout") from exc
        return process.returncode or 0, output[: self.max_output_bytes].decode("utf-8", errors="replace")

    async def status(self, workspace_id: str) -> dict[str, object]:
        code, output = await self._run(workspace_id, "status", "--porcelain=v1", "-z", "-b")
        if code != 0:
            raise GitServiceError("The workspace is not a Git repository", code="not_git_repo")
        tokens = output.split("\x00")
        header = tokens.pop(0) if tokens else ""
        branch, ahead, behind = self._parse_branch_header(header)
        files: list[dict[str, object]] = []
        index = 0
        while index < len(tokens):
            entry = tokens[index]
            index += 1
            if not entry or len(entry) < 3:
                continue
            xy, path = entry[:2], entry[3:]
            if xy[0] in {"R", "C"} and index < len(tokens) and tokens[index]:
                path = tokens[index]
                index += 1
            conflict = xy in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
            staged = xy[0] not in {" ", "?"} and not conflict
            working = xy[1] not in {" ", "?"} and not conflict
            section = "conflicts" if conflict else "untracked" if xy == "??" else "staged" if staged and not working else "changes" if working and not staged else "staged_and_changed" if staged and working else "changes"
            files.append({"index": xy[0], "worktree": xy[1], "path": path, "section": section, "conflict": conflict})
        return {
            "is_repository": True,
            "branch": branch,
            "ahead": ahead,
            "behind": behind,
            "files": files,
            "staged": [item for item in files if item["section"] in {"staged", "staged_and_changed"}],
            "changes": [item for item in files if item["section"] in {"changes", "staged_and_changed"}],
            "untracked": [item for item in files if item["section"] == "untracked"],
            "conflicts": [item for item in files if item["section"] == "conflicts"],
        }

    @staticmethod
    def _parse_branch_header(header: str) -> tuple[str, int, int]:
        value = header.removeprefix("## ")
        branch = value.removeprefix("No commits yet on ").split("...", 1)[0] or "HEAD"
        ahead_match = re.search(r"ahead (\d+)", value)
        behind_match = re.search(r"behind (\d+)", value)
        return branch, int(ahead_match.group(1)) if ahead_match else 0, int(behind_match.group(1)) if behind_match else 0

    async def diff(self, workspace_id: str, path: str | None = None, scope: str = "working") -> str:
        if scope not in {"working", "staged", "head"}:
            raise GitServiceError("Unsupported diff scope", code="invalid_git_argument")
        args = ["diff", "--no-ext-diff", "--no-color"]
        if scope == "staged":
            args.append("--cached")
        elif scope == "head":
            args.append("HEAD")
        if path:
            self._validate_paths(workspace_id, [path], allow_missing=True)
            args.extend(["--", path])
        code, output = await self._run(workspace_id, *args)
        if code != 0:
            raise GitServiceError("Unable to read Git diff", code="git_operation_failed")
        return output

    async def diff_stat(self, workspace_id: str, scope: str = "working") -> str:
        if scope not in {"working", "staged", "head"}:
            raise GitServiceError("Unsupported diff scope", code="invalid_git_argument")
        args = ["diff", "--stat", "--no-ext-diff", "--no-color"]
        if scope == "staged":
            args.append("--cached")
        elif scope == "head":
            args.append("HEAD")
        code, output = await self._run(workspace_id, *args)
        if code != 0:
            raise GitServiceError("Unable to read Git diff statistics", code="git_operation_failed")
        return output

    async def compare_branches(self, workspace_id: str, base: str, target: str) -> str:
        self._validate_ref(base)
        self._validate_ref(target)
        code, output = await self._run(
            workspace_id, "diff", "--stat", "--no-ext-diff", "--no-color", f"{base}...{target}"
        )
        if code != 0:
            raise GitServiceError("Unable to compare Git branches", code="git_operation_failed")
        return output

    async def stage(self, workspace_id: str, paths: list[str]) -> str:
        self._validate_paths(workspace_id, paths, allow_missing=True)
        return await self._successful(workspace_id, "add", "--", *paths, message="Unable to stage selected files")

    async def stage_all(self, workspace_id: str) -> str:
        return await self._successful(workspace_id, "add", "-A", message="Unable to stage all changes")

    async def unstage(self, workspace_id: str, paths: list[str]) -> str:
        self._validate_paths(workspace_id, paths, allow_missing=True)
        return await self._successful(workspace_id, "restore", "--staged", "--", *paths, message="Unable to unstage selected files")

    async def unstage_all(self, workspace_id: str) -> str:
        return await self._successful(workspace_id, "restore", "--staged", ".", message="Unable to unstage all changes")

    async def commit(self, workspace_id: str, message: str, *, amend: bool = False, signoff: bool = False) -> str:
        message = message.strip()
        if not message or len(message) > 2000 or "\x00" in message:
            raise GitServiceError("A commit message is required", code="invalid_commit_message")
        args = ["commit", "--message", message]
        if amend:
            args.append("--amend")
        if signoff:
            args.append("--signoff")
        return await self._successful(workspace_id, *args, message="Commit failed")

    async def discard(self, workspace_id: str, paths: list[str]) -> str | None:
        self._validate_paths(workspace_id, paths, allow_missing=True)
        checkpoint_id: str | None = None
        if self.checkpoint_service:
            changes: list[ProposedChange] = []
            for path in paths:
                current_path = self.workspace_service.safe_path(workspace_id, path)
                if not current_path.is_file():
                    raise GitServiceError("Only existing text-file changes can be discarded safely", code="discard_requires_checkpoint")
                try:
                    current = current_path.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    raise GitServiceError("Binary changes cannot be checkpointed", code="binary_file") from exc
                head = await self._show_head(workspace_id, path)
                changes.append(ProposedChange(path=path, change_type="modify", original_hash=content_hash(current), proposed_content=head, explanation="Git discard checkpoint"))
            checkpoint = self.checkpoint_service.create(workspace_id, changes, task_id="git-discard")
            checkpoint_id = checkpoint.checkpoint_id
        await self._successful(workspace_id, "restore", "--", *paths, message="Unable to discard changes")
        return checkpoint_id

    async def _show_head(self, workspace_id: str, path: str) -> str:
        code, output = await self._run(workspace_id, "show", f"HEAD:{path}")
        if code != 0:
            raise GitServiceError(f"Cannot read HEAD version of {path}", code="git_operation_failed")
        return output

    async def branches(self, workspace_id: str) -> dict[str, object]:
        code, output = await self._run(workspace_id, "branch", "--format=%(HEAD)\t%(refname:short)")
        if code != 0:
            raise GitServiceError("Unable to list branches", code="git_operation_failed")
        names = [{"name": line.split("\t", 1)[-1], "current": line.startswith("*")} for line in output.splitlines() if line.strip()]
        return {"current": next((item["name"] for item in names if item["current"]), None), "branches": names}

    async def create_branch(self, workspace_id: str, name: str, *, checkout: bool = True) -> str:
        self._validate_ref(name)
        return await self._successful(workspace_id, "switch" if checkout else "branch", *(["-c", name] if checkout else [name]), message="Unable to create branch")

    async def checkout(self, workspace_id: str, name: str) -> str:
        self._validate_ref(name)
        return await self._successful(workspace_id, "switch", name, message="Unable to switch branch")

    async def delete_branch(self, workspace_id: str, name: str) -> str:
        self._validate_ref(name)
        return await self._successful(workspace_id, "branch", "-d", name, message="Unable to delete branch")

    async def merge(self, workspace_id: str, name: str) -> str:
        self._validate_ref(name)
        return await self._successful(workspace_id, "merge", "--no-edit", name, message="Merge failed")

    async def rebase(self, workspace_id: str, name: str) -> str:
        self._validate_ref(name)
        return await self._successful(workspace_id, "rebase", name, message="Rebase failed")

    async def stash(self, workspace_id: str, action: str = "list", name: str | None = None) -> list[dict[str, str]] | str:
        if action == "list":
            code, output = await self._run(workspace_id, "stash", "list")
            if code != 0:
                raise GitServiceError("Unable to list stashes", code="git_operation_failed")
            return [{"ref": line.split(":", 1)[0], "message": line} for line in output.splitlines() if line]
        if action not in {"push", "apply", "pop", "drop"}:
            raise GitServiceError("Unsupported stash action", code="invalid_git_argument")
        args = ["stash", action]
        if name:
            if action == "push":
                if len(name) > 500 or "\x00" in name:
                    raise GitServiceError("Invalid stash message", code="invalid_git_argument")
                args.extend(["-m", name])
            elif re.fullmatch(r"stash@\{\d+\}", name):
                args.append(name)
            else:
                raise GitServiceError("Invalid stash reference", code="invalid_git_argument")
        return await self._successful(workspace_id, *args, message="Stash operation failed")

    async def remote(self, workspace_id: str, action: str, remote: str = "origin", branch: str | None = None) -> str:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", remote) or action not in {"fetch", "pull", "push"}:
            raise GitServiceError("Invalid remote operation", code="invalid_git_argument")
        args = [action, remote]
        if branch:
            self._validate_ref(branch)
            args.append(branch)
        return await self._successful(workspace_id, *args, message=f"Git {action} failed")

    async def set_upstream(self, workspace_id: str, remote: str, branch: str) -> str:
        self._validate_ref(branch)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", remote):
            raise GitServiceError("Invalid remote name", code="invalid_git_argument")
        return await self._successful(workspace_id, "push", "--set-upstream", remote, branch, message="Unable to set upstream")

    async def history(self, workspace_id: str, limit: int = 20) -> list[dict[str, str]]:
        bounded_limit = max(1, min(limit, 100))
        code, output = await self._run(workspace_id, "log", f"-n{bounded_limit}", "--date=short", "--pretty=format:%H%x09%h%x09%ad%x09%s")
        if code != 0:
            raise GitServiceError("Unable to read Git commit history", code="git_operation_failed")
        commits: list[dict[str, str]] = []
        for line in output.splitlines():
            commit_hash, short_hash, date, message = (line.split("\t", 3) + ["", "", "", ""])[:4]
            if commit_hash:
                commits.append({"hash": commit_hash, "short_hash": short_hash, "date": date, "message": message})
        return commits

    async def show_commit(self, workspace_id: str, commit: str) -> str:
        self._validate_ref(commit)
        return await self._successful(workspace_id, "show", "--stat", "--no-renames", commit, message="Unable to show commit")

    async def blame(self, workspace_id: str, path: str) -> str:
        self._validate_paths(workspace_id, [path])
        return await self._successful(workspace_id, "blame", "--", path, message="Unable to read Git blame")

    async def init(self, workspace_id: str) -> str:
        return await self._successful(workspace_id, "init", message="Unable to initialize Git repository")

    async def clone(self, url: str, target_path: str) -> str:
        if not self._valid_clone_url(url):
            raise GitServiceError("Only validated HTTPS or SSH Git URLs are allowed", code="invalid_clone_url")
        target = Path(target_path).expanduser().resolve()
        if target.exists() or not target.name or target.name in {".", ".."}:
            raise GitServiceError("Clone target must be a new directory", code="invalid_clone_target")
        roots = self.workspace_service.authorized_roots
        if roots and not any(target.parent == root or root in target.parent.parents for root in roots):
            raise GitServiceError("Clone target is outside the authorized workspace roots", code="workspace_not_authorized")
        git = shutil.which("git")
        if not git:
            raise GitServiceError("Git is not installed or is not available on PATH", code="git_unavailable")
        env = {key: value for key, value in os.environ.items() if not key.upper().endswith("_API_KEY") and not key.upper().endswith("_TOKEN")}
        env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
        process = await asyncio.create_subprocess_exec(git, "--no-pager", "clone", url, str(target), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env)
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout=self.timeout_seconds * 4)
        except asyncio.TimeoutError as exc:
            if os.name == "nt":
                await asyncio.to_thread(subprocess_taskkill, process.pid)
            else:
                process.kill()
            await process.communicate()
            raise GitServiceError("Git clone timed out", code="git_timeout") from exc
        text = output[: self.max_output_bytes].decode("utf-8", errors="replace")
        if process.returncode:
            raise GitServiceError("Git clone failed", code="git_operation_failed")
        return text

    @staticmethod
    def _valid_clone_url(value: str) -> bool:
        if any(character.isspace() for character in value) or "\x00" in value:
            return False
        if value.startswith("git@"):
            return bool(re.fullmatch(r"git@[A-Za-z0-9.-]+:[A-Za-z0-9_./-]+(?:\.git)?", value))
        parsed_url = urlparse(value)
        return parsed_url.scheme in {"https", "ssh"} and bool(parsed_url.netloc) and not parsed_url.username and not parsed_url.password

    async def _successful(self, workspace_id: str, *args: str, message: str) -> str:
        code, output = await self._run(workspace_id, *args)
        if code != 0:
            raise GitServiceError(message, code="git_operation_failed")
        return output

    def _validate_paths(self, workspace_id: str, paths: list[str], *, allow_missing: bool = False) -> None:
        if not paths or len(paths) > 100:
            raise GitServiceError("At least one file path is required", code="invalid_git_path")
        for path in paths:
            if path.startswith("-") or "\x00" in path:
                raise GitServiceError("Invalid Git path", code="invalid_git_path")
            resolved = self.workspace_service.safe_path(workspace_id, path, must_exist=not allow_missing)
            if self.workspace_service._is_sensitive(resolved):
                raise GitServiceError("Sensitive files cannot be passed to Git operations", code="sensitive_file")

    def _validate_ref(self, value: str) -> None:
        if not value or value.startswith("-") or not self._branch_name.fullmatch(value):
            raise GitServiceError("Invalid Git ref", code="invalid_git_argument")


def subprocess_taskkill(pid: int) -> None:
    """Terminate a Git process tree on Windows without invoking a shell."""
    executable = shutil.which("taskkill")
    if executable:
        import subprocess

        subprocess.run([executable, "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
