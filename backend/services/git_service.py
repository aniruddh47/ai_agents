"""Validated Git operations for an authorized Mantis workspace."""

from __future__ import annotations

import asyncio
import base64
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse

from backend.agents.development.schemas import ProposedChange
from backend.core.security import redact_secrets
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
        env = self._git_environment()
        env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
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
            if "not a git repository" in output.lower():
                return {"is_repository": False, "branch": None, "upstream": None, "ahead": 0, "behind": 0, "files": [], "staged": [], "changes": [], "untracked": [], "conflicts": []}
            raise GitServiceError("The workspace is not a Git repository", code="not_git_repo")
        tokens = output.split("\x00")
        header = tokens.pop(0) if tokens else ""
        branch, upstream, ahead, behind = self._parse_branch_header(header)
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
            files.append({"index": xy[0], "worktree": xy[1], "path": path, "original_path": entry[3:] if xy[0] in {"R", "C"} else None, "section": section, "conflict": conflict})
        return {
            "is_repository": True,
            "branch": branch,
            "upstream": upstream,
            "ahead": ahead,
            "behind": behind,
            "files": files,
            "staged": [item for item in files if item["section"] in {"staged", "staged_and_changed"}],
            "changes": [item for item in files if item["section"] in {"changes", "staged_and_changed"}],
            "untracked": [item for item in files if item["section"] == "untracked"],
            "conflicts": [item for item in files if item["section"] == "conflicts"],
        }

    @staticmethod
    def _parse_branch_header(header: str) -> tuple[str, str | None, int, int]:
        value = header.removeprefix("## ")
        left, separator, right = value.partition("...")
        branch = left.removeprefix("No commits yet on ") or "HEAD"
        upstream = right.split(" ", 1)[0] if separator and right else None
        ahead_match = re.search(r"ahead (\d+)", value)
        behind_match = re.search(r"behind (\d+)", value)
        return branch, upstream, int(ahead_match.group(1)) if ahead_match else 0, int(behind_match.group(1)) if behind_match else 0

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

    async def diff_contents(self, workspace_id: str, path: str, scope: str = "working") -> dict[str, str]:
        if scope not in {"working", "staged", "head"}:
            raise GitServiceError("Unsupported diff scope", code="invalid_git_argument")
        self._validate_paths(workspace_id, [path], allow_missing=True)

        async def blob(revision: str) -> str | None:
            object_spec = f":{path}" if revision == "INDEX" else f"{revision}:{path}"
            code, value = await self._run(workspace_id, "show", object_spec)
            return value if code == 0 else None

        if scope == "staged":
            original, modified = await blob("HEAD"), await blob("INDEX")
        elif scope == "head":
            original = await blob("HEAD")
            modified_path = self.workspace_service.safe_path(workspace_id, path, must_exist=False)
            modified = self._read_diff_text(modified_path)
        else:
            original = await blob("INDEX")
            if original is None:
                original = await blob("HEAD")
            modified_path = self.workspace_service.safe_path(workspace_id, path, must_exist=False)
            modified = self._read_diff_text(modified_path)
        original = original or ""
        modified = modified or ""
        if len(original.encode("utf-8")) > self.workspace_service.max_read_bytes or len(modified.encode("utf-8")) > self.workspace_service.max_read_bytes:
            raise GitServiceError("Diff preview exceeds the 2 MB text limit", code="file_too_large")
        return {"original": original, "modified": modified}

    def _read_diff_text(self, path: Path) -> str:
        if not path.is_file():
            return ""
        if path.stat().st_size > self.workspace_service.max_read_bytes:
            raise GitServiceError("Diff preview exceeds the 2 MB text limit", code="file_too_large")
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise GitServiceError("Binary files cannot be shown in the text diff viewer", code="binary_file") from exc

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
        status = await self.status(workspace_id)
        if not amend and not status["staged"]:
            raise GitServiceError("Stage at least one change before committing", code="nothing_staged")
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
        code, output = await self._run(workspace_id, "branch", "-a", "--format=%(HEAD)%09%(refname)%09%(upstream:short)")
        if code != 0:
            raise GitServiceError("Unable to list branches", code="git_operation_failed")
        names = []
        for line in output.splitlines():
            current, full_ref, *tracking = line.split("\t")
            is_remote = full_ref.startswith("refs/remotes/")
            name = full_ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")
            if name.endswith("/HEAD"):
                continue
            names.append({"name": name, "current": current == "*", "remote": is_remote, "upstream": tracking[0] if tracking else ""})
        return {"current": next((item["name"] for item in names if item["current"]), None), "branches": names}

    async def remotes(self, workspace_id: str) -> list[dict[str, str]]:
        code, output = await self._run(workspace_id, "remote", "-v")
        if code != 0:
            raise GitServiceError("Unable to list Git remotes", code="git_operation_failed")
        values: dict[str, dict[str, str]] = {}
        for line in output.splitlines():
            parts = line.split("\t")
            if len(parts) != 2:
                continue
            name, rest = parts
            url, _, kind = rest.rpartition(" ")
            parsed = urlparse(url)
            if parsed.scheme and parsed.netloc:
                safe_netloc = parsed.hostname or parsed.netloc
                if parsed.port:
                    safe_netloc += f":{parsed.port}"
                url = parsed._replace(netloc=safe_netloc).geturl()
            values.setdefault(name, {})[kind.strip("() ")] = url
        return [{"name": name, "fetch_url": value.get("fetch", ""), "push_url": value.get("push", value.get("fetch", ""))} for name, value in values.items()]

    async def set_remote(self, workspace_id: str, name: str, url: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name) or not self._valid_clone_url(url):
            raise GitServiceError("Enter a valid remote name and HTTPS or SSH URL", code="invalid_git_argument")
        code, _ = await self._run(workspace_id, "remote", "get-url", name)
        action = "set-url" if code == 0 else "add"
        return await self._successful(workspace_id, "remote", action, name, url, message="Unable to configure Git remote")

    async def tags(self, workspace_id: str) -> list[dict[str, str]]:
        code, output = await self._run(workspace_id, "for-each-ref", "--sort=-creatordate", "--format=%(refname:short)%09%(objectname:short)%09%(creatordate:short)%09%(subject)", "refs/tags")
        if code != 0:
            raise GitServiceError("Unable to list Git tags", code="git_operation_failed")
        values = []
        for line in output.splitlines():
            name, _, date, message = (line.split("\t", 3) + ["", "", "", ""])[:4]
            if name:
                values.append({"name": name, "date": date, "message": message})
        return values

    async def create_tag(self, workspace_id: str, name: str, target: str | None = None, message: str = "") -> str:
        self._validate_ref(name)
        args = ["tag"]
        if message:
            if len(message) > 500 or "\x00" in message:
                raise GitServiceError("Invalid tag message", code="invalid_git_argument")
            args.extend(["-a", name, "-m", message])
        else:
            args.append(name)
        if target:
            self._validate_ref(target)
            args.append(target)
        return await self._successful(workspace_id, *args, message="Unable to create tag")

    async def delete_tag(self, workspace_id: str, name: str) -> str:
        self._validate_ref(name)
        return await self._successful(workspace_id, "tag", "-d", name, message="Unable to delete tag")

    async def rename_branch(self, workspace_id: str, old_name: str, new_name: str) -> str:
        self._validate_ref(old_name)
        self._validate_ref(new_name)
        return await self._successful(workspace_id, "branch", "-m", old_name, new_name, message="Unable to rename branch")

    async def create_branch(self, workspace_id: str, name: str, *, checkout: bool = True) -> str:
        self._validate_ref(name)
        return await self._successful(workspace_id, "switch" if checkout else "branch", *(["-c", name] if checkout else [name]), message="Unable to create branch")

    async def checkout(self, workspace_id: str, name: str) -> str:
        self._validate_ref(name)
        return await self._successful(workspace_id, "switch", name, message="Unable to switch branch")

    async def delete_branch(self, workspace_id: str, name: str) -> str:
        self._validate_ref(name)
        if name.startswith("remotes/") or name.startswith("origin/"):
            raise GitServiceError("Remote branches cannot be deleted from this view", code="invalid_git_argument")
        if (await self.status(workspace_id))["branch"] == name:
            raise GitServiceError("Switch to another branch before deleting the active branch", code="active_branch")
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
        args = [action]
        if action == "pull":
            args.append("--ff-only")
        args.append(remote)
        if branch:
            self._validate_ref(branch)
            args.append(branch)
        return await self._successful(workspace_id, *args, message=f"Git {action} failed")

    async def set_upstream(self, workspace_id: str, remote: str, branch: str, local_branch: str | None = None) -> str:
        self._validate_ref(branch)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", remote):
            raise GitServiceError("Invalid remote name", code="invalid_git_argument")
        local = local_branch or branch
        self._validate_ref(local)
        return await self._successful(workspace_id, "branch", f"--set-upstream-to={remote}/{branch}", local, message="Unable to set upstream")

    async def publish_branch(self, workspace_id: str, remote: str, branch: str) -> str:
        self._validate_ref(branch)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", remote):
            raise GitServiceError("Invalid remote name", code="invalid_git_argument")
        return await self._successful(workspace_id, "push", "--set-upstream", remote, branch, message="Unable to publish branch")

    async def history(self, workspace_id: str, limit: int = 20) -> list[dict[str, str]]:
        bounded_limit = max(1, min(limit, 100))
        code, output = await self._run(workspace_id, "log", "--graph", "--decorate", f"-n{bounded_limit}", "--pretty=format:%H%x09%h%x09%an%x09%aI%x09%s%x09%P")
        if code != 0:
            raise GitServiceError("Unable to read Git commit history", code="git_operation_failed")
        commits: list[dict[str, str]] = []
        for line in output.splitlines():
            graph_and_hash, separator, data = line.partition("\t")
            commit_hash = graph_and_hash[-40:] if len(graph_and_hash) >= 40 else ""
            graph = graph_and_hash[:-40].rstrip() if commit_hash else ""
            short_hash, author, date, message, parents = (data.split("\t", 4) + ["", "", "", "", ""])[:5] if separator else ("", "", "", "", "")
            if commit_hash:
                commits.append({"hash": commit_hash, "short_hash": short_hash, "author": author, "date": date, "message": message, "parents": parents, "graph": graph})
        return commits

    async def show_commit(self, workspace_id: str, commit: str) -> str:
        self._validate_ref(commit)
        return await self._successful(workspace_id, "show", "--format=fuller", "--stat", "--no-renames", commit, message="Unable to show commit")

    async def revert(self, workspace_id: str, commit: str) -> str:
        self._validate_ref(commit)
        return await self._successful(workspace_id, "revert", "--no-edit", commit, message="Unable to revert commit")

    async def cherry_pick(self, workspace_id: str, commit: str) -> str:
        self._validate_ref(commit)
        return await self._successful(workspace_id, "cherry-pick", commit, message="Unable to cherry-pick commit")

    async def reset(self, workspace_id: str, commit: str, mode: str = "mixed") -> str:
        self._validate_ref(commit)
        if mode not in {"soft", "mixed"}:
            raise GitServiceError("Reset supports soft or mixed mode only", code="invalid_git_argument")
        return await self._successful(workspace_id, "reset", f"--{mode}", commit, message="Unable to reset to commit")

    async def conflict_stages(self, workspace_id: str, path: str) -> dict[str, str | None]:
        self._validate_paths(workspace_id, [path], allow_missing=True)
        current = await self.status(workspace_id)
        if path not in {str(item["path"]) for item in current["conflicts"]}:
            raise GitServiceError("The selected file has no merge conflict", code="not_a_conflict")
        stages: dict[str, str | None] = {}
        for name, stage in (("base", 1), ("current", 2), ("incoming", 3)):
            code, content = await self._run(workspace_id, "show", f":{stage}:{path}")
            stages[name] = content if code == 0 else None
        return stages

    async def resolve_conflict(self, workspace_id: str, path: str, resolution: str, content: str | None = None) -> str:
        stages = await self.conflict_stages(workspace_id, path)
        if resolution == "manual":
            if content is None or len(content.encode("utf-8")) > self.workspace_service.max_read_bytes or "\x00" in content:
                raise GitServiceError("Manual conflict resolution must be a text file under 2 MB", code="invalid_conflict_resolution")
            selected = content
        elif resolution == "current":
            selected = stages["current"]
        elif resolution == "incoming":
            selected = stages["incoming"]
        elif resolution == "both":
            selected = "\n".join(value.rstrip("\n") for value in (stages["current"], stages["incoming"]) if value is not None) + "\n"
        else:
            raise GitServiceError("Choose current, incoming, both, or manual", code="invalid_conflict_resolution")
        safe = self.workspace_service.safe_path(workspace_id, path, must_exist=False)
        if selected is None:
            if safe.exists():
                safe.unlink()
            return await self._successful(workspace_id, "add", "-u", "--", path, message="Unable to stage conflict resolution")
        safe.parent.mkdir(parents=True, exist_ok=True)
        safe.write_text(selected, encoding="utf-8")
        return await self._successful(workspace_id, "add", "--", path, message="Unable to stage conflict resolution")

    async def blame(self, workspace_id: str, path: str) -> str:
        self._validate_paths(workspace_id, [path])
        return await self._successful(workspace_id, "blame", "--", path, message="Unable to read Git blame")

    async def init(self, workspace_id: str) -> str:
        return await self._successful(workspace_id, "init", message="Unable to initialize Git repository")

    async def clone(self, url: str, target_path: str, auth_token: str | None = None) -> str:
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
        env = self._git_environment()
        env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
        if auth_token and urlparse(url).hostname == "github.com":
            encoded = base64.b64encode(f"x-access-token:{auth_token}".encode("utf-8")).decode("ascii")
            env.update({
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {encoded}",
            })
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
        if parsed_url.scheme == "ssh":
            return bool(parsed_url.hostname and parsed_url.username in {None, "git"} and not parsed_url.password)
        return parsed_url.scheme == "https" and bool(parsed_url.netloc) and not parsed_url.username and not parsed_url.password

    @staticmethod
    def _git_environment() -> dict[str, str]:
        sensitive_markers = ("_TOKEN", "_SECRET", "_API_KEY", "_PRIVATE_KEY", "ENCRYPTION_KEY")
        env = {key: value for key, value in os.environ.items() if not any(marker in key.upper() for marker in sensitive_markers)}
        env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
        return env

    async def _successful(self, workspace_id: str, *args: str, message: str) -> str:
        code, output = await self._run(workspace_id, *args)
        if code != 0:
            detail = redact_secrets(output.strip())[:800]
            raise GitServiceError(f"{message}: {detail}" if detail else message, code="git_operation_failed")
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
