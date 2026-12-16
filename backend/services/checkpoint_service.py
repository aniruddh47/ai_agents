"""Hash-aware local checkpoints for approved Mantis changes."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from backend.agents.development.schemas import ProposedChange
from backend.services.workspace_service import WorkspaceError, WorkspaceService


def content_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass
class CheckpointFile:
    path: str
    original_content: str | None
    applied_content: str
    original_hash: str | None
    applied_hash: str


@dataclass
class Checkpoint:
    checkpoint_id: str
    workspace_id: str
    files: list[CheckpointFile]
    task_id: str | None = None
    workspace_root: str | None = None


class CheckpointService:
    """Stores checkpoints in application-managed local storage, never Git reset."""

    def __init__(self, workspace_service: WorkspaceService, storage_path: str | Path | None = None):
        self.workspace_service = workspace_service
        self._checkpoints: dict[str, Checkpoint] = {}
        self._restored: set[str] = set()
        if storage_path is None:
            storage_path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "checkpoints.json"
        self.storage_path = Path(storage_path)
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.storage_path.parent / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except (OSError, PermissionError):
            self.storage_path = Path(tempfile.gettempdir()) / "Mantis" / "checkpoints.json"
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.storage_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, UnicodeDecodeError):
            return
        for raw in data.get("checkpoints", []):
            files = [CheckpointFile(**item) for item in raw.get("files", [])]
            checkpoint = Checkpoint(raw["checkpoint_id"], raw["workspace_id"], files, raw.get("task_id"), raw.get("workspace_root"))
            self._checkpoints[checkpoint.checkpoint_id] = checkpoint
        self._restored = set(data.get("restored", []))

    def _persist(self) -> None:
        payload = {
            "checkpoints": [
                {
                    "checkpoint_id": checkpoint.checkpoint_id,
                    "workspace_id": checkpoint.workspace_id,
                    "task_id": checkpoint.task_id,
                    "workspace_root": checkpoint.workspace_root,
                    "files": [vars(item) for item in checkpoint.files],
                }
                for checkpoint in self._checkpoints.values()
            ],
            "restored": sorted(self._restored),
        }
        temporary = self.storage_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.storage_path)

    def create(self, workspace_id: str, changes: list[ProposedChange], *, task_id: str | None = None) -> Checkpoint:
        files: list[CheckpointFile] = []
        for change in changes:
            path = self.workspace_service.safe_path(workspace_id, change.path)
            original: str | None = None
            if path.exists():
                try:
                    original = path.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    raise WorkspaceError(f"Cannot checkpoint binary file: {change.path}", code="binary_file") from exc
            files.append(
                CheckpointFile(
                    path=change.path,
                    original_content=original,
                    applied_content=change.proposed_content,
                    original_hash=content_hash(original) if original is not None else None,
                    applied_hash=content_hash(change.proposed_content),
                )
            )
        checkpoint = Checkpoint(uuid.uuid4().hex, workspace_id, files, task_id, str(self.workspace_service.root_for(workspace_id)))
        self._checkpoints[checkpoint.checkpoint_id] = checkpoint
        self._persist()
        return checkpoint

    def apply(
        self,
        workspace_id: str,
        changes: list[ProposedChange],
        *,
        checkpoint_id: str | None = None,
        task_id: str | None = None,
    ) -> Checkpoint:
        existing = self._checkpoints.get(checkpoint_id) if checkpoint_id else None
        if existing and existing.workspace_id != workspace_id:
            raise WorkspaceError("Checkpoint does not belong to this workspace", code="workspace_mismatch")
        existing_paths = {item.path for item in existing.files} if existing else set()
        if existing and any(change.path in existing_paths for change in changes):
            raise WorkspaceError("This change was already approved", code="duplicate_approval")

        snapshots: list[CheckpointFile] = []
        for change in changes:
            path = self.workspace_service.safe_path(workspace_id, change.path)
            current = None
            if path.exists():
                try:
                    current = path.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    raise WorkspaceError(f"Cannot modify binary file: {change.path}", code="binary_file") from exc
            if change.change_type == "modify" and (current is None or content_hash(current) != change.original_hash):
                raise WorkspaceError(f"File changed since the proposal was generated: {change.path}", code="stale_change")
            if change.change_type == "create" and path.exists():
                raise WorkspaceError(f"File already exists: {change.path}", code="stale_change")
            snapshots.append(
                CheckpointFile(
                    path=change.path,
                    original_content=current,
                    applied_content=change.proposed_content,
                    original_hash=content_hash(current) if current is not None else None,
                    applied_hash=content_hash(change.proposed_content),
                )
            )

        checkpoint = existing or Checkpoint(uuid.uuid4().hex, workspace_id, [], task_id, str(self.workspace_service.root_for(workspace_id)))
        try:
            for change in changes:
                if change.change_type == "create":
                    self.workspace_service.create_file(workspace_id, change.path, change.proposed_content)
                else:
                    self.workspace_service.save_file(workspace_id, change.path, change.proposed_content)
        except Exception as exc:
            self._rollback(workspace_id, snapshots)
            if isinstance(exc, WorkspaceError):
                raise
            raise WorkspaceError("AI changes could not be applied; the attempted writes were rolled back", code="apply_failed") from exc

        checkpoint.files.extend(snapshots)
        self._checkpoints[checkpoint.checkpoint_id] = checkpoint
        self._persist()
        return checkpoint

    def _rollback(self, workspace_id: str, snapshots: list[CheckpointFile]) -> None:
        for item in reversed(snapshots):
            path = self.workspace_service.safe_path(workspace_id, item.path)
            if item.original_content is None:
                if path.exists() and path.is_file():
                    path.unlink()
            else:
                self.workspace_service.save_file(workspace_id, item.path, item.original_content)

    def inspect(self, checkpoint_id: str) -> dict[str, object]:
        """Return non-mutating checkpoint state for review/debugging UI."""
        checkpoint = self._checkpoints.get(checkpoint_id)
        if checkpoint is None:
            raise WorkspaceError("Unknown checkpoint", code="unknown_checkpoint")
        conflicts: list[str] = []
        for item in checkpoint.files:
            try:
                path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
                current = path.read_text(encoding="utf-8") if path.exists() else None
                if current is None or content_hash(current) != item.applied_hash:
                    conflicts.append(item.path)
            except (WorkspaceError, OSError, UnicodeDecodeError):
                conflicts.append(item.path)
        return {
            "checkpoint_id": checkpoint.checkpoint_id,
            "task_id": checkpoint.task_id,
            "workspace_id": checkpoint.workspace_id,
            "files": [item.path for item in checkpoint.files],
            "restored": checkpoint_id in self._restored,
            "conflicts": conflicts,
            "can_undo": checkpoint_id not in self._restored and not conflicts,
        }

    def history(self, *, task_id: str | None = None) -> list[dict[str, object]]:
        """Return checkpoint history without changing files or Git state."""
        checkpoints = [item for item in self._checkpoints.values() if not task_id or item.task_id == task_id]
        return [self.inspect(item.checkpoint_id) for item in checkpoints]

    def undo(self, checkpoint_id: str) -> None:
        if checkpoint_id in self._restored:
            raise WorkspaceError("This AI checkpoint has already been restored", code="checkpoint_already_restored")
        try:
            checkpoint = self._checkpoints[checkpoint_id]
        except KeyError as exc:
            raise WorkspaceError("Unknown checkpoint", code="unknown_checkpoint") from exc
        try:
            self.workspace_service.root_for(checkpoint.workspace_id)
        except WorkspaceError:
            if not checkpoint.workspace_root:
                raise WorkspaceError("Checkpoint workspace is no longer available", code="unknown_workspace")
            checkpoint.workspace_id, _ = self.workspace_service.open_workspace(checkpoint.workspace_root)
        for item in checkpoint.files:
            path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
            current = path.read_text(encoding="utf-8") if path.exists() and path.is_file() else None
            if current is None or content_hash(current) != item.applied_hash:
                raise WorkspaceError(f"Cannot undo because the file changed after AI approval: {item.path}", code="restore_conflict")
        for item in checkpoint.files:
            path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
            if item.original_content is None:
                path.unlink()
            else:
                self.workspace_service.save_file(checkpoint.workspace_id, item.path, item.original_content)
        self._restored.add(checkpoint_id)
        self._persist()
