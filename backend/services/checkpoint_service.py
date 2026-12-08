"""In-memory, hash-aware checkpoints for approved Mantis changes."""

from __future__ import annotations

import hashlib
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


@dataclass
class Checkpoint:
    checkpoint_id: str
    workspace_id: str
    files: list[CheckpointFile]


class CheckpointService:
    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service
        self._checkpoints: dict[str, Checkpoint] = {}

    def create(self, workspace_id: str, changes: list[ProposedChange]) -> Checkpoint:
        files: list[CheckpointFile] = []
        for change in changes:
            path = self.workspace_service.safe_path(workspace_id, change.path)
            original = path.read_text(encoding="utf-8") if path.exists() else None
            files.append(CheckpointFile(change.path, original, change.proposed_content))
        checkpoint = Checkpoint(uuid.uuid4().hex, workspace_id, files)
        self._checkpoints[checkpoint.checkpoint_id] = checkpoint
        return checkpoint

    def apply(self, workspace_id: str, changes: list[ProposedChange]) -> Checkpoint:
        for change in changes:
            path = self.workspace_service.safe_path(workspace_id, change.path)
            current = path.read_text(encoding="utf-8") if path.exists() else None
            if change.change_type == "modify" and (current is None or content_hash(current) != change.original_hash):
                raise WorkspaceError(f"File changed since the proposal was generated: {change.path}", code="stale_change")
            if change.change_type == "create" and path.exists():
                raise WorkspaceError(f"File already exists: {change.path}", code="stale_change")
        checkpoint = self.create(workspace_id, changes)
        for change in changes:
            if change.change_type == "create":
                self.workspace_service.create_file(workspace_id, change.path, change.proposed_content)
            else:
                self.workspace_service.save_file(workspace_id, change.path, change.proposed_content)
        return checkpoint

    def undo(self, checkpoint_id: str) -> None:
        try:
            checkpoint = self._checkpoints[checkpoint_id]
        except KeyError as exc:
            raise WorkspaceError("Unknown checkpoint", code="unknown_checkpoint") from exc
        for item in checkpoint.files:
            path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
            current = path.read_text(encoding="utf-8") if path.exists() else None
            if current is None or content_hash(current) != content_hash(item.applied_content):
                raise WorkspaceError(f"Cannot undo because the file changed after AI approval: {item.path}", code="restore_conflict")
        for item in checkpoint.files:
            path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
            if item.original_content is None:
                path.unlink()
            else:
                self.workspace_service.save_file(checkpoint.workspace_id, item.path, item.original_content)
