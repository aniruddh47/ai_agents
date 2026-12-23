"""Authorized local workspace and file operations for Mantis."""

from __future__ import annotations

import re
import shutil
import uuid
import base64
import fnmatch
import json
import mimetypes
import os
import tempfile
import time
from pathlib import Path
from typing import Callable, Iterable

from backend.core.exceptions import FrameworkError
from backend.agents.development.schemas import FilePreviewResponse, ReplaceRequest, SearchRequest, SearchResult, WorkspaceFile
from backend.agents.development.utils import language_for_path


class WorkspaceError(FrameworkError):
    code = "workspace_error"


class WorkspaceService:
    ignored_directories = {
        ".git",
        ".venv",
        ".venv-py311",
        ".python312",
        "node_modules",
        "__pycache__",
        "dist",
        "build",
        ".pytest_cache",
        ".expo",
        ".gradle",
        "coverage",
        ".cache",
        "cache",
        "Cache",
        "Pods",
        "target",
        "out",
        ".next",
        ".nuxt",
        ".mypy_cache",
        ".turbo",
        ".vite",
    }
    ignored_names = {".env", ".env.example", "id_rsa", "id_ed25519"}
    sensitive_suffixes = {".pem", ".key"}
    max_read_bytes = 2_000_000

    def __init__(self, authorized_roots: list[str | Path] | None = None, identity_path: str | Path | None = None) -> None:
        self._workspaces: dict[str, Path] = {}
        self._trusted_workspaces: set[str] = set()
        self._authorized_roots = [Path(root).expanduser().resolve() for root in (authorized_roots or [])]
        self._identity_path = Path(identity_path) if identity_path is not None else None
        self._workspace_identities: dict[str, dict[str, object]] = self._load_workspace_identities()

    @staticmethod
    def canonical_workspace_path(raw_path: str | Path) -> tuple[Path, str]:
        """Resolve aliases before identity lookup, including Windows casing."""
        root = Path(raw_path).expanduser().resolve(strict=True)
        canonical = os.path.normcase(os.path.normpath(str(root)))
        return root, canonical

    def _load_workspace_identities(self) -> dict[str, dict[str, object]]:
        identity_paths = []
        if self._identity_path is not None:
            identity_paths.append(self._identity_path)
            fallback = self._fallback_identity_path()
            if fallback != self._identity_path:
                identity_paths.append(fallback)
        identity_path = next((path for path in identity_paths if path.is_file()), None)
        if identity_path is None:
            return {}
        try:
            payload = json.loads(identity_path.read_text(encoding="utf-8"))
            raw = payload.get("workspaces", {}) if isinstance(payload, dict) else {}
            if not isinstance(raw, dict):
                return {}
            result: dict[str, dict[str, object]] = {}
            for path, value in raw.items():
                if isinstance(path, str) and isinstance(value, dict) and isinstance(value.get("workspace_id"), str):
                    canonical = os.path.normcase(os.path.normpath(str(Path(path).expanduser().resolve(strict=False))))
                    # Workspace identity survives restart; trust does not. A
                    # caller must explicitly trust the workspace in the new
                    # backend session before protected operations are allowed.
                    identity = {"workspace_id": value["workspace_id"], "trusted": False}
                    previous = result.get(canonical)
                    if previous is None or previous.get("workspace_id") == identity["workspace_id"]:
                        result[canonical] = identity
                    else:
                        # A legacy file may contain aliases that collapse to one
                        # path but disagree on identity. Keep that path unresolved;
                        # open_workspace will issue a fresh identity instead of
                        # silently selecting one ambiguous record.
                        result.pop(canonical, None)
            return result
        except (OSError, ValueError, TypeError):
            return {}

    @staticmethod
    def _fallback_identity_path() -> Path:
        return Path(tempfile.gettempdir()) / "Mantis" / "workspace-identities.json"

    def _write_workspace_identities(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps({"version": 1, "workspaces": self._workspace_identities}, sort_keys=True), encoding="utf-8")
        temporary.replace(path)

    def _save_workspace_identities(self) -> None:
        if self._identity_path is None:
            return
        try:
            self._write_workspace_identities(self._identity_path)
        except OSError:
            fallback = self._fallback_identity_path()
            if fallback == self._identity_path:
                raise
            self._identity_path = fallback
            self._write_workspace_identities(fallback)

    def restore_persisted_identities(self, candidates: Iterable[tuple[str | Path, str]]) -> dict[str, str]:
        """Adopt only path-to-ID mappings that persisted data proves unambiguous."""
        grouped: dict[str, set[str]] = {}
        for raw_path, workspace_id in candidates:
            if not raw_path or not workspace_id:
                continue
            try:
                _, canonical = self.canonical_workspace_path(raw_path)
            except (OSError, ValueError, WorkspaceError):
                continue
            grouped.setdefault(canonical, set()).add(str(workspace_id))

        adopted: dict[str, str] = {}
        changed = False
        for canonical, workspace_ids in grouped.items():
            if len(workspace_ids) != 1:
                continue
            workspace_id = next(iter(workspace_ids))
            existing = self._workspace_identities.get(canonical)
            if existing is not None and existing.get("workspace_id") != workspace_id:
                continue
            if existing is None:
                self._workspace_identities[canonical] = {"workspace_id": workspace_id, "trusted": False}
                changed = True
            adopted[canonical] = workspace_id
        if changed:
            self._save_workspace_identities()
        return adopted

    @property
    def authorized_roots(self) -> list[Path]:
        return list(self._authorized_roots)

    def list_authorized_roots(self) -> list[str]:
        return [str(root) for root in self._authorized_roots]

    def _check_workspace_root(self, root: Path) -> None:
        if not self._authorized_roots:
            return
        if not any(root == allowed or allowed in root.parents for allowed in self._authorized_roots):
            raise WorkspaceError(
                "This folder is outside the configured Mantis workspace roots",
                code="workspace_not_authorized",
            )

    def open_workspace(self, raw_path: str, *, trusted: bool = False) -> tuple[str, Path]:
        root, canonical = self.canonical_workspace_path(raw_path)
        if not root.is_dir():
            raise WorkspaceError("Workspace path must be a directory", code="invalid_workspace")
        self._check_workspace_root(root)
        identity = self._workspace_identities.get(canonical)
        workspace_id = str(identity["workspace_id"]) if identity else uuid.uuid4().hex
        changed = identity is None
        if identity is None:
            identity = {"workspace_id": workspace_id, "trusted": False}
            self._workspace_identities[canonical] = identity
        if trusted and not bool(identity.get("trusted")):
            identity["trusted"] = True
            changed = True
        self._workspaces[workspace_id] = root
        if trusted:
            self._trusted_workspaces.add(workspace_id)
        if changed:
            self._save_workspace_identities()
        return workspace_id, root

    def is_trusted(self, workspace_id: str) -> bool:
        return workspace_id in self._trusted_workspaces

    @classmethod
    def is_edit_protected(cls, relative_path: str) -> bool:
        protected = cls.ignored_directories | {".mantis"}
        return any(part.casefold() in protected for part in Path(relative_path).parts)

    def root_for(self, workspace_id: str) -> Path:
        try:
            return self._workspaces[workspace_id]
        except KeyError as exc:
            raise WorkspaceError("Unknown workspace", code="unknown_workspace") from exc

    @classmethod
    def _is_sensitive(cls, path: Path) -> bool:
        name = path.name.lower()
        return (
            name in cls.ignored_names
            or name.startswith(".env.")
            or name.startswith("id_rsa")
            or name.startswith("id_ed25519")
            or path.suffix.lower() in cls.sensitive_suffixes
        )

    @staticmethod
    def _gitignore_patterns(root: Path) -> list[str]:
        gitignore = root / ".gitignore"
        if not gitignore.is_file():
            return []
        try:
            return [
                line.strip()
                for line in gitignore.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ]
        except (OSError, UnicodeDecodeError):
            return []

    @classmethod
    def _is_gitignored(cls, root: Path, relative: Path, patterns: list[str]) -> bool:
        relative_text = relative.as_posix()
        name = relative.name
        ignored = False
        for raw_pattern in patterns:
            negated = raw_pattern.startswith("!")
            pattern = raw_pattern[1:] if negated else raw_pattern
            pattern = pattern.replace("\\", "/").lstrip("/")
            directory_pattern = pattern.rstrip("/")
            if not directory_pattern:
                continue
            if "/" not in directory_pattern:
                matches = fnmatch.fnmatch(name, directory_pattern) or any(fnmatch.fnmatch(part, directory_pattern) for part in relative.parts)
            else:
                matches = fnmatch.fnmatch(relative_text, directory_pattern) or fnmatch.fnmatch(relative_text, f"{directory_pattern}/*")
            if matches:
                ignored = not negated
        return ignored

    def safe_path(self, workspace_id: str, relative_path: str, *, must_exist: bool = False) -> Path:
        root = self.root_for(workspace_id)
        if not relative_path or Path(relative_path).is_absolute():
            raise WorkspaceError("Only workspace-relative paths are allowed", code="invalid_path")
        raw_candidate = root / Path(relative_path)
        current = root
        for part in Path(relative_path).parts:
            current = current / part
            is_junction = getattr(current, "is_junction", lambda: False)()
            if current.is_symlink() or is_junction:
                raise WorkspaceError("Symbolic links and junctions are not allowed", code="linked_path")
        candidate = (root / Path(relative_path)).resolve(strict=False)
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise WorkspaceError("Path escapes the authorized workspace", code="path_escape") from exc
        if must_exist and not candidate.exists():
            raise WorkspaceError("Path does not exist", code="not_found")
        return candidate

    def list_files(
        self,
        workspace_id: str,
        *,
        include_excluded: bool = False,
        max_files: int | None = None,
        max_duration_seconds: float | None = None,
        max_total_bytes: int | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> list[WorkspaceFile]:
        files, _ = self.list_files_with_metadata(
            workspace_id,
            include_excluded=include_excluded,
            max_files=max_files,
            max_duration_seconds=max_duration_seconds,
            max_total_bytes=max_total_bytes,
            cancel_check=cancel_check,
        )
        return files

    def list_files_with_metadata(
        self,
        workspace_id: str,
        *,
        include_excluded: bool = False,
        max_files: int | None = None,
        max_duration_seconds: float | None = None,
        max_total_bytes: int | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[list[WorkspaceFile], dict[str, int | bool]]:
        """Discover files without following links or descending into ignored trees.

        The old implementation used ``Path.rglob`` and filtered after the
        traversal.  That made dependency trees expensive and gave callers no
        way to cancel.  This bounded scandir walk prunes directories before
        descending and reports whether limits interrupted discovery.
        """
        root = self.root_for(workspace_id)
        output: list[WorkspaceFile] = []
        patterns = self._gitignore_patterns(root)
        started = time.monotonic()
        files_discovered = 0
        files_skipped = 0
        total_bytes = 0
        complete = True
        stack: list[tuple[Path, Path]] = [(root, Path("."))]
        visited: set[tuple[int, int]] = set()

        while stack:
            if cancel_check and cancel_check():
                complete = False
                break
            if max_duration_seconds is not None and time.monotonic() - started >= max_duration_seconds:
                complete = False
                break
            current, current_relative = stack.pop()
            try:
                stat = current.stat()
                identity = (int(getattr(stat, "st_dev", 0)), int(getattr(stat, "st_ino", 0)))
                if identity != (0, 0) and identity in visited:
                    files_skipped += 1
                    continue
                if identity != (0, 0):
                    visited.add(identity)
                entries = sorted(os.scandir(current), key=lambda item: item.name.casefold())
            except (OSError, PermissionError):
                files_skipped += 1
                continue

            for entry in reversed(entries):
                if cancel_check and cancel_check():
                    complete = False
                    break
                if max_duration_seconds is not None and time.monotonic() - started >= max_duration_seconds:
                    complete = False
                    break
                relative = Path(entry.name) if current_relative == Path(".") else current_relative / entry.name
                if self._is_sensitive(Path(entry.name)):
                    files_skipped += 1
                    continue
                ignored = any(part in self.ignored_directories for part in relative.parts) or self._is_gitignored(root, relative, patterns)
                try:
                    is_link = entry.is_symlink()
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_file = entry.is_file(follow_symlinks=False)
                except OSError:
                    files_skipped += 1
                    continue
                if is_link:
                    files_skipped += 1
                    continue
                if is_dir:
                    if ignored and not include_excluded:
                        files_skipped += 1
                        continue
                    output.append(WorkspaceFile(path=relative.as_posix(), kind="directory"))
                    stack.append((Path(entry.path), relative))
                    continue
                if not is_file or (ignored and not include_excluded):
                    files_skipped += 1
                    continue
                try:
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    files_skipped += 1
                    continue
                if size > self.max_read_bytes:
                    files_skipped += 1
                    continue
                if max_total_bytes is not None and total_bytes + size > max_total_bytes:
                    files_skipped += 1
                    complete = False
                    break
                if max_files is not None and files_discovered >= max_files:
                    complete = False
                    break
                output.append(WorkspaceFile(path=relative.as_posix(), kind="file", size=size))
                files_discovered += 1
                total_bytes += size
            if not complete:
                break
        output.sort(key=lambda item: item.path.casefold())
        return output, {
            "complete": complete,
            "files_discovered": files_discovered,
            "files_skipped": files_skipped,
            "total_bytes": total_bytes,
        }

    def preview_file(self, workspace_id: str, relative_path: str) -> FilePreviewResponse:
        path = self.safe_path(workspace_id, relative_path, must_exist=True)
        if path.is_dir() or self._is_sensitive(path):
            raise WorkspaceError("File is not previewable through Mantis", code="file_not_readable")
        size = path.stat().st_size
        if size > self.max_read_bytes:
            raise WorkspaceError("File exceeds the Mantis size limit", code="file_too_large")
        mime_type, _ = mimetypes.guess_type(path.name)
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".svg", ".webp"}:
            data = base64.b64encode(path.read_bytes()).decode("ascii")
            return FilePreviewResponse(
                path=relative_path.replace("\\", "/"),
                kind="image",
                content=f"data:{mime_type or 'application/octet-stream'};base64,{data}",
                mime_type=mime_type or "application/octet-stream",
                language=language_for_path(relative_path),
                size=size,
            )
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return FilePreviewResponse(
                path=relative_path.replace("\\", "/"),
                kind="binary",
                mime_type=mime_type or "application/octet-stream",
                message="This binary file cannot be rendered in the editor.",
                language=language_for_path(relative_path),
                size=size,
            )
        return FilePreviewResponse(
            path=relative_path.replace("\\", "/"),
            kind="text",
            content=content,
            mime_type=mime_type or "text/plain",
            language=language_for_path(relative_path),
            size=size,
        )

    def read_file(self, workspace_id: str, relative_path: str) -> tuple[str, int]:
        path = self.safe_path(workspace_id, relative_path, must_exist=True)
        if path.is_dir() or path.stat().st_size > self.max_read_bytes or self._is_sensitive(path):
            raise WorkspaceError("File is not readable through Mantis", code="file_not_readable")
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError("Binary or non-UTF-8 files are not supported", code="binary_file") from exc
        return content, len(content.encode("utf-8"))

    def save_file(self, workspace_id: str, relative_path: str, content: str) -> int:
        path = self.safe_path(workspace_id, relative_path)
        if self._is_sensitive(path):
            raise WorkspaceError("Sensitive files cannot be edited through Mantis", code="sensitive_file")
        if len(content.encode("utf-8")) > self.max_read_bytes:
            raise WorkspaceError("File exceeds the Mantis size limit", code="file_too_large")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="")
        return len(content.encode("utf-8"))

    def create_file(self, workspace_id: str, relative_path: str, content: str = "") -> int:
        path = self.safe_path(workspace_id, relative_path)
        if self._is_sensitive(path):
            raise WorkspaceError("Sensitive files cannot be created through Mantis", code="sensitive_file")
        if path.exists():
            raise WorkspaceError("A file or folder already exists at this path", code="already_exists")
        if len(content.encode("utf-8")) > self.max_read_bytes:
            raise WorkspaceError("File exceeds the Mantis size limit", code="file_too_large")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="")
        return len(content.encode("utf-8"))

    def create_folder(self, workspace_id: str, relative_path: str) -> None:
        path = self.safe_path(workspace_id, relative_path)
        if self._is_sensitive(path):
            raise WorkspaceError("Sensitive folders cannot be created through Mantis", code="sensitive_file")
        if path.exists():
            raise WorkspaceError("A file or folder already exists at this path", code="already_exists")
        path.mkdir(parents=True)

    def rename(self, workspace_id: str, relative_path: str, new_name: str) -> str:
        source = self.safe_path(workspace_id, relative_path, must_exist=True)
        if not new_name or Path(new_name).name != new_name or new_name in {".", ".."}:
            raise WorkspaceError("A simple new file or folder name is required", code="invalid_path")
        target = self.safe_path(workspace_id, str(source.parent.relative_to(self.root_for(workspace_id)) / new_name))
        if self._is_sensitive(source) or self._is_sensitive(target):
            raise WorkspaceError("Sensitive files cannot be renamed through Mantis", code="sensitive_file")
        if target.exists():
            raise WorkspaceError("A file or folder already exists at the target path", code="already_exists")
        source.rename(target)
        return target.relative_to(self.root_for(workspace_id)).as_posix()

    def delete(self, workspace_id: str, relative_path: str) -> None:
        path = self.safe_path(workspace_id, relative_path, must_exist=True)
        if path == self.root_for(workspace_id) or self._is_sensitive(path):
            raise WorkspaceError("This path cannot be deleted through Mantis", code="protected_path")
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()

    def copy(self, workspace_id: str, source_path: str, destination_path: str) -> None:
        source = self.safe_path(workspace_id, source_path, must_exist=True)
        destination = self.safe_path(workspace_id, destination_path)
        self._assert_tree_has_no_links(source)
        if self._is_sensitive(source) or self._is_sensitive(destination):
            raise WorkspaceError("Sensitive files cannot be copied through Mantis", code="sensitive_file")
        if destination.exists():
            raise WorkspaceError("A file or folder already exists at the destination", code="already_exists")
        if source.is_dir():
            shutil.copytree(source, destination, symlinks=False)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)

    @staticmethod
    def _assert_tree_has_no_links(path: Path) -> None:
        """Reject nested links before copying a directory."""

        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise WorkspaceError("Symbolic links and junctions are not allowed", code="linked_path")
        if not path.is_dir():
            return
        for current, directories, files in os.walk(path, followlinks=False):
            current_path = Path(current)
            for name in [*directories, *files]:
                candidate = current_path / name
                if candidate.is_symlink() or getattr(candidate, "is_junction", lambda: False)():
                    raise WorkspaceError("Symbolic links and junctions are not allowed", code="linked_path")

    def move(self, workspace_id: str, source_path: str, destination_path: str) -> None:
        source = self.safe_path(workspace_id, source_path, must_exist=True)
        destination = self.safe_path(workspace_id, destination_path)
        if self._is_sensitive(source) or self._is_sensitive(destination):
            raise WorkspaceError("Sensitive files cannot be moved through Mantis", code="sensitive_file")
        if destination.exists():
            raise WorkspaceError("A file or folder already exists at the destination", code="already_exists")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))

    def search(self, workspace_id: str, request: SearchRequest) -> list[SearchResult]:
        root = self.root_for(workspace_id)
        base = self.safe_path(workspace_id, request.path) if request.path else root
        try:
            query = request.query
            if request.whole_word:
                query = rf"\b(?:{query if request.use_regex else re.escape(query)})\b"
            pattern = re.compile(
                query if request.use_regex or request.whole_word else re.escape(query),
                0 if request.case_sensitive else re.IGNORECASE,
            )
        except re.error as exc:
            raise WorkspaceError("Search query is not a valid regular expression", code="invalid_search") from exc
        results: list[SearchResult] = []
        files = [base] if base.is_file() else base.rglob("*")
        for path in files:
            if len(results) >= request.max_results:
                break
            if not path.is_file() or path.is_symlink() or self._is_sensitive(path):
                continue
            relative = path.relative_to(root)
            patterns = self._gitignore_patterns(root)
            if any(part in self.ignored_directories for part in relative.parts) or self._is_gitignored(root, relative, patterns) or path.stat().st_size > self.max_read_bytes:
                continue
            if request.include_globs and not any(fnmatch.fnmatch(relative.as_posix(), glob) for glob in request.include_globs):
                continue
            if request.exclude_globs and any(fnmatch.fnmatch(relative.as_posix(), glob) for glob in request.exclude_globs):
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(lines, start=1):
                if pattern.search(line):
                    results.append(SearchResult(path=relative.as_posix(), line=number, preview=line[:500]))
                    if len(results) >= request.max_results:
                        break
        return results

    def replace(self, workspace_id: str, request: ReplaceRequest) -> list[tuple[str, str, str, int]]:
        """Return safe, in-memory replacements; the API applies them through checkpoints."""
        root = self.root_for(workspace_id)
        selected = {path.replace("\\", "/") for path in request.paths}
        base_request = SearchRequest.model_validate(request.model_dump(exclude={"replacement", "paths"}))
        base = self.safe_path(workspace_id, request.path) if request.path else root
        try:
            query = request.query
            if request.whole_word:
                query = rf"\b(?:{query if request.use_regex else re.escape(query)})\b"
            pattern = re.compile(query if request.use_regex or request.whole_word else re.escape(query), 0 if request.case_sensitive else re.IGNORECASE)
        except re.error as exc:
            raise WorkspaceError("Search query is not a valid regular expression", code="invalid_search") from exc
        results: list[tuple[str, str, str, int]] = []
        candidates = [base] if base.is_file() else base.rglob("*")
        for path in candidates:
            if not path.is_file() or path.is_symlink() or self._is_sensitive(path):
                continue
            relative = path.relative_to(root).as_posix()
            if selected and relative not in selected:
                continue
            if relative in {".gitignore"} or any(part in self.ignored_directories for part in Path(relative).parts):
                continue
            if self._is_gitignored(root, Path(relative), self._gitignore_patterns(root)) or path.stat().st_size > self.max_read_bytes:
                continue
            if base_request.include_globs and not any(fnmatch.fnmatch(relative, glob) for glob in base_request.include_globs):
                continue
            if base_request.exclude_globs and any(fnmatch.fnmatch(relative, glob) for glob in base_request.exclude_globs):
                continue
            try:
                original = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            updated, count = pattern.subn(request.replacement, original)
            if count:
                results.append((relative, original, updated, count))
        return results

