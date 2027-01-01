"""Hash-aware local checkpoints for approved Mantis changes."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.agents.development.schemas import ProposedChange
from backend.core.security import redact_secrets, redaction_placeholder_would_replace_secret
from backend.services.protected_storage import (
    decode_protected_text,
    encode_protected_text,
    interprocess_file_lock,
)
from backend.services.workspace_service import WorkspaceError, WorkspaceService


def content_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _normalized_content_hash(value: str) -> str:
    """Compatibility comparison for producers that read text with universal newlines."""
    return content_hash(value.replace("\r\n", "\n").replace("\r", "\n"))


def _preserve_line_endings(original: str | None, proposed: str) -> str:
    """Keep an existing file's newline convention while applying new text."""
    if original is None:
        return proposed
    newline = "\r\n" if "\r\n" in original else "\n"
    normalized = proposed.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.replace("\n", newline)


@dataclass
class CheckpointFile:
    path: str
    original_content: str | None
    applied_content: str
    original_hash: str | None
    applied_hash: str
    # A delete operation has no applied file.  Keep this explicit so an empty
    # file and a missing file are never confused during rollback/undo.
    applied_exists: bool = True


@dataclass
class Checkpoint:
    checkpoint_id: str
    workspace_id: str
    files: list[CheckpointFile]
    task_id: str | None = None
    workspace_root: str | None = None
    operation_state: str = "applied"
    created_at: str = ""
    recovery_errors: list[str] | None = None
    pending_paths: list[str] | None = None


class CheckpointService:
    """Stores checkpoints in application-managed local storage, never Git reset."""

    def __init__(self, workspace_service: WorkspaceService, storage_path: str | Path | None = None):
        self.workspace_service = workspace_service
        self._checkpoints: dict[str, Checkpoint] = {}
        self._restored: set[str] = set()
        if storage_path is None:
            storage_path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "checkpoints.json"
        self.storage_path = Path(storage_path)
        # No shared probe file and no silent switch to another store.
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self._load()

    @property
    def _storage_lock_path(self) -> Path:
        return self.storage_path.with_name(self.storage_path.name + ".lock")

    def _load_unlocked(self) -> None:
        self._checkpoints.clear()
        self._restored.clear()
        try:
            data = json.loads(decode_protected_text(self.storage_path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return
        except ValueError as exc:
            # A damaged store is not an empty one: the next save would erase it.
            raise WorkspaceError("Checkpoint storage is damaged", code="checkpoint_storage_damaged") from exc
        for raw in data.get("checkpoints", []):
            files = [CheckpointFile(**item) for item in raw.get("files", [])]
            checkpoint = Checkpoint(
                raw["checkpoint_id"], raw["workspace_id"], files, raw.get("task_id"), raw.get("workspace_root"),
                raw.get("operation_state", "applied"), raw.get("created_at", datetime.now(timezone.utc).isoformat()), raw.get("recovery_errors", []),
                raw.get("pending_paths", []),
            )
            self._checkpoints[checkpoint.checkpoint_id] = checkpoint
        self._restored = set(data.get("restored", []))

    def _load(self) -> None:
        # Nothing to read yet, so do not leave a lock file beside the store.
        # Every mutation still locks and reloads.
        if not self.storage_path.exists():
            return
        with interprocess_file_lock(self._storage_lock_path):
            self._load_unlocked()

    def _persist_unlocked(self) -> None:
        payload = {
            "checkpoints": [
                {
                    "checkpoint_id": checkpoint.checkpoint_id,
                    "workspace_id": checkpoint.workspace_id,
                    "task_id": checkpoint.task_id,
                    "workspace_root": checkpoint.workspace_root,
                    "operation_state": checkpoint.operation_state,
                    "created_at": checkpoint.created_at,
                    "recovery_errors": checkpoint.recovery_errors or [],
                    "pending_paths": checkpoint.pending_paths or [],
                    "files": [vars(item) for item in checkpoint.files],
                }
                for checkpoint in self._checkpoints.values()
            ],
            "restored": sorted(self._restored),
        }
        temporary = self.storage_path.with_name(
            f"{self.storage_path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
        )
        try:
            with temporary.open("w", encoding="utf-8", newline="") as target:
                target.write(encode_protected_text(json.dumps(payload, ensure_ascii=False)))
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.storage_path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def _persist(self) -> None:
        with interprocess_file_lock(self._storage_lock_path):
            self._persist_unlocked()

    def create(self, workspace_id: str, changes: list[ProposedChange], *, task_id: str | None = None) -> Checkpoint:
        with interprocess_file_lock(self._storage_lock_path):
            self._load_unlocked()
            return self._create_locked(workspace_id, changes, task_id=task_id)

    def _create_locked(self, workspace_id: str, changes: list[ProposedChange], *, task_id: str | None = None) -> Checkpoint:
        files: list[CheckpointFile] = []
        for change in changes:
            path = self.workspace_service.safe_path(workspace_id, change.path)
            if self.workspace_service.is_edit_protected(change.path) or self.workspace_service._is_sensitive(path):
                raise WorkspaceError(f"Protected path cannot be edited: {change.path}", code="protected_path")
            original: str | None = None
            if path.exists():
                try:
                    with path.open("r", encoding="utf-8", newline="") as source:
                        original = source.read()
                except UnicodeDecodeError as exc:
                    raise WorkspaceError(f"Cannot checkpoint binary file: {change.path}", code="binary_file") from exc
            files.append(
                CheckpointFile(
                    path=change.path,
                    original_content=original,
                    applied_content=change.proposed_content,
                    original_hash=content_hash(original) if original is not None else None,
                    applied_hash=content_hash(change.proposed_content),
                    applied_exists=change.change_type != "delete",
                )
            )
        checkpoint = Checkpoint(uuid.uuid4().hex, workspace_id, files, task_id, str(self.workspace_service.root_for(workspace_id)), "applied", datetime.now(timezone.utc).isoformat(), [])
        self._checkpoints[checkpoint.checkpoint_id] = checkpoint
        self._persist_unlocked()
        return checkpoint

    def apply(
        self,
        workspace_id: str,
        changes: list[ProposedChange],
        *,
        checkpoint_id: str | None = None,
        task_id: str | None = None,
    ) -> Checkpoint:
        with interprocess_file_lock(self._storage_lock_path):
            self._load_unlocked()
            return self._apply_locked(
                workspace_id, changes, checkpoint_id=checkpoint_id, task_id=task_id
            )

    def _apply_locked(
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
            if self.workspace_service.is_edit_protected(change.path) or self.workspace_service._is_sensitive(path):
                raise WorkspaceError(f"Protected path cannot be edited: {change.path}", code="protected_path")
            current = None
            if path.exists():
                try:
                    with path.open("r", encoding="utf-8", newline="") as source:
                        current = source.read()
                except UnicodeDecodeError as exc:
                    raise WorkspaceError(f"Cannot modify binary file: {change.path}", code="binary_file") from exc
            if change.change_type == "modify" and (
                current is None
                or (content_hash(current) != change.original_hash and _normalized_content_hash(current) != change.original_hash)
            ):
                raise WorkspaceError(f"File changed since the proposal was generated: {change.path}", code="stale_change")
            if current is not None and redaction_placeholder_would_replace_secret(current, change.proposed_content):
                raise WorkspaceError(
                    "Proposed content would overwrite protected secret material with a redaction placeholder",
                    code="secret_redaction_writeback",
                )
            if redact_secrets(change.proposed_content) != change.proposed_content:
                raise WorkspaceError(
                    "Proposed content contains protected secret material and cannot be processed",
                    code="secret_content_blocked",
                )
            if change.change_type == "create" and path.exists():
                raise WorkspaceError(f"File already exists: {change.path}", code="stale_change")
            if change.change_type == "delete" and (
                current is None
                or (content_hash(current) != change.original_hash and _normalized_content_hash(current) != change.original_hash)
            ):
                raise WorkspaceError(f"File changed since the proposal was generated: {change.path}", code="stale_change")
            change.proposed_content = _preserve_line_endings(current, change.proposed_content)
            snapshots.append(
                CheckpointFile(
                    path=change.path,
                    original_content=current,
                    applied_content=change.proposed_content,
                    original_hash=content_hash(current) if current is not None else None,
                    applied_hash=content_hash(change.proposed_content),
                    applied_exists=change.change_type != "delete",
                )
            )

        checkpoint = existing or Checkpoint(uuid.uuid4().hex, workspace_id, [], task_id, str(self.workspace_service.root_for(workspace_id)), "applying", datetime.now(timezone.utc).isoformat(), [])
        if existing:
            checkpoint.operation_state = "applying"
            checkpoint.recovery_errors = []
        checkpoint.files.extend(snapshots)
        checkpoint.pending_paths = [item.path for item in snapshots]
        self._checkpoints[checkpoint.checkpoint_id] = checkpoint
        # Persist the exact recovery intent before the first mutation. Startup
        # reconciliation can then distinguish Mantis writes from later edits.
        self._persist_unlocked()
        try:
            for change in changes:
                if change.change_type == "create":
                    self.workspace_service.create_file(workspace_id, change.path, change.proposed_content)
                elif change.change_type == "delete":
                    self.workspace_service.delete(workspace_id, change.path)
                else:
                    self.workspace_service.save_file(workspace_id, change.path, change.proposed_content)
        except Exception as exc:
            rollback_errors = self._rollback(workspace_id, snapshots)
            if existing and not rollback_errors:
                checkpoint.files = [item for item in checkpoint.files if item not in snapshots]
            checkpoint.operation_state = "applied" if not rollback_errors and existing else "interrupted_rolled_back" if not rollback_errors else "recovery_required"
            checkpoint.recovery_errors = rollback_errors
            checkpoint.pending_paths = [] if not rollback_errors else checkpoint.pending_paths
            if not existing and not rollback_errors:
                checkpoint.files = snapshots
            self._persist_unlocked()
            message = "Approved changes failed; rollback completed." if not rollback_errors else "Approved changes failed and automatic rollback was incomplete: " + "; ".join(rollback_errors)
            if isinstance(exc, WorkspaceError):
                raise WorkspaceError(message, code="apply_failed" if not rollback_errors else "partial_apply_recovery") from exc
            raise WorkspaceError(message, code="apply_failed" if not rollback_errors else "partial_apply_recovery") from exc

        checkpoint.operation_state = "applied"
        checkpoint.recovery_errors = []
        checkpoint.pending_paths = []
        self._persist_unlocked()
        return checkpoint

    def _read_current(self, workspace_id: str, relative_path: str) -> str | None:
        path = self.workspace_service.safe_path(workspace_id, relative_path)
        if not path.exists() or not path.is_file():
            return None
        with path.open("r", encoding="utf-8", newline="") as source:
            return source.read()

    def _matches_original(self, current: str | None, item: CheckpointFile) -> bool:
        return (current is None and item.original_content is None) or (
            current is not None and item.original_content is not None and content_hash(current) == item.original_hash
        )

    @staticmethod
    def _matches_applied(current: str | None, item: CheckpointFile) -> bool:
        if not item.applied_exists:
            return current is None
        return current is not None and content_hash(current) == item.applied_hash

    def _rollback(self, workspace_id: str, snapshots: list[CheckpointFile]) -> list[str]:
        errors: list[str] = []
        for item in reversed(snapshots):
            try:
                current = self._read_current(workspace_id, item.path)
                if self._matches_original(current, item):
                    continue
                if not self._matches_applied(current, item):
                    errors.append(f"{item.path}: current content changed during rollback; preserved user content")
                    continue
                path = self.workspace_service.safe_path(workspace_id, item.path)
                if item.original_content is None:
                    path.unlink()
                else:
                    self.workspace_service.save_file(workspace_id, item.path, item.original_content)
            except Exception as exc:
                errors.append(f"{item.path}: rollback failed ({type(exc).__name__}: {exc})")
        return errors

    def inspect(self, checkpoint_id: str) -> dict[str, object]:
        """Return non-mutating checkpoint state for review/debugging UI."""
        checkpoint = self._checkpoints.get(checkpoint_id)
        if checkpoint is None:
            raise WorkspaceError("Unknown checkpoint", code="unknown_checkpoint")
        conflicts: list[str] = []
        for item in checkpoint.files:
            try:
                path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
                if path.exists():
                    with path.open("r", encoding="utf-8", newline="") as source:
                        current = source.read()
                else:
                    current = None
                matches = self._matches_applied(current, item)
                if current is not None and checkpoint.task_id == "git-discard":
                    matches = matches or _normalized_content_hash(current) == _normalized_content_hash(item.applied_content)
                if not matches:
                    conflicts.append(item.path)
            except (WorkspaceError, OSError, UnicodeDecodeError):
                conflicts.append(item.path)
        return {
            "checkpoint_id": checkpoint.checkpoint_id,
            "task_id": checkpoint.task_id,
            "workspace_id": checkpoint.workspace_id,
            "files": [item.path for item in checkpoint.files],
            "restored": checkpoint_id in self._restored,
            "operation_state": checkpoint.operation_state,
            "recovery_errors": checkpoint.recovery_errors or [],
            "conflicts": conflicts,
            "can_undo": checkpoint.operation_state == "applied" and checkpoint_id not in self._restored and not conflicts,
        }

    def history(self, *, task_id: str | None = None) -> list[dict[str, object]]:
        """Return checkpoint history without changing files or Git state."""
        checkpoints = [item for item in self._checkpoints.values() if not task_id or item.task_id == task_id]
        return [self.inspect(item.checkpoint_id) for item in checkpoints]

    def undo(self, checkpoint_id: str) -> None:
        with interprocess_file_lock(self._storage_lock_path):
            self._load_unlocked()
            self._undo_locked(checkpoint_id)

    def _undo_locked(self, checkpoint_id: str) -> None:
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
        if checkpoint.operation_state != "applied":
            raise WorkspaceError("Checkpoint requires recovery before it can be undone", code="checkpoint_recovery_required")
        for item in checkpoint.files:
            path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
            if path.exists() and path.is_file():
                with path.open("r", encoding="utf-8", newline="") as source:
                    current = source.read()
            else:
                current = None
            matches = self._matches_applied(current, item)
            if current is not None and checkpoint.task_id == "git-discard":
                matches = matches or _normalized_content_hash(current) == _normalized_content_hash(item.applied_content)
            if not matches:
                raise WorkspaceError(f"Cannot undo because the file changed after AI approval: {item.path}", code="restore_conflict")
        checkpoint.operation_state = "restoring"
        checkpoint.recovery_errors = []
        checkpoint.pending_paths = [item.path for item in checkpoint.files]
        self._persist_unlocked()
        errors: list[str] = []
        for item in checkpoint.files:
            try:
                current = self._read_current(checkpoint.workspace_id, item.path)
                matches_applied = self._matches_applied(current, item)
                if current is not None and checkpoint.task_id == "git-discard":
                    matches_applied = matches_applied or _normalized_content_hash(current) == _normalized_content_hash(item.applied_content)
                if not matches_applied:
                    errors.append(f"{item.path}: content changed during undo; preserved current file")
                    continue
                path = self.workspace_service.safe_path(checkpoint.workspace_id, item.path)
                if item.original_content is None:
                    path.unlink()
                else:
                    self.workspace_service.save_file(checkpoint.workspace_id, item.path, item.original_content)
            except Exception as exc:
                errors.append(f"{item.path}: restore failed ({type(exc).__name__}: {exc})")
        if errors:
            checkpoint.operation_state = "recovery_required"
            checkpoint.recovery_errors = errors
            self._persist_unlocked()
            raise WorkspaceError("Undo was incomplete and needs recovery: " + "; ".join(errors), code="restore_conflict")
        checkpoint.operation_state = "restored"
        checkpoint.recovery_errors = []
        checkpoint.pending_paths = []
        self._restored.add(checkpoint_id)
        self._persist_unlocked()

    def checkpoints_for_task(self, task_id: str) -> list[Checkpoint]:
        return [checkpoint for checkpoint in self._checkpoints.values() if checkpoint.task_id == task_id]

    def reconcile_workspace(self, workspace_id: str) -> list[dict[str, object]]:
        """Recover interrupted apply/undo intents only when hashes prove ownership."""
        with interprocess_file_lock(self._storage_lock_path):
            self._load_unlocked()
            return self._reconcile_workspace_locked(workspace_id)

    def _reconcile_workspace_locked(self, workspace_id: str) -> list[dict[str, object]]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        results: list[dict[str, object]] = []
        rebound = False
        for checkpoint in self._checkpoints.values():
            if not checkpoint.workspace_root or Path(checkpoint.workspace_root).resolve() != root:
                continue
            if checkpoint.workspace_id != workspace_id:
                checkpoint.workspace_id = workspace_id
                rebound = True
            if checkpoint.operation_state not in {"applying", "restoring"}:
                continue
            errors: list[str] = []
            restoring = checkpoint.operation_state == "restoring"
            pending_paths = set(checkpoint.pending_paths or [item.path for item in checkpoint.files])
            pending_files = [item for item in checkpoint.files if item.path in pending_paths]
            for item in pending_files:
                try:
                    current = self._read_current(workspace_id, item.path)
                    if restoring:
                        if self._matches_original(current, item):
                            continue
                        if not self._matches_applied(current, item):
                            errors.append(f"{item.path}: unexpected content; preserved")
                            continue
                    else:
                        if self._matches_original(current, item):
                            continue
                        if not self._matches_applied(current, item):
                            errors.append(f"{item.path}: unexpected content; preserved")
                            continue
                    path = self.workspace_service.safe_path(workspace_id, item.path)
                    if item.original_content is None:
                        if path.exists():
                            path.unlink()
                    else:
                        self.workspace_service.save_file(workspace_id, item.path, item.original_content)
                except Exception as exc:
                    errors.append(f"{item.path}: recovery failed ({type(exc).__name__}: {exc})")
            if errors:
                checkpoint.operation_state = "recovery_required"
                checkpoint.recovery_errors = errors
            elif restoring:
                checkpoint.operation_state = "restored"
                checkpoint.recovery_errors = []
                checkpoint.pending_paths = []
                self._restored.add(checkpoint.checkpoint_id)
            elif len(pending_files) < len(checkpoint.files):
                checkpoint.files = [item for item in checkpoint.files if item.path not in pending_paths]
                checkpoint.operation_state = "applied"
                checkpoint.recovery_errors = []
                checkpoint.pending_paths = []
            else:
                checkpoint.operation_state = "interrupted_rolled_back"
                checkpoint.recovery_errors = []
                checkpoint.pending_paths = []
            self._persist_unlocked()
            results.append({"checkpoint_id": checkpoint.checkpoint_id, "task_id": checkpoint.task_id, "operation_state": checkpoint.operation_state, "errors": list(checkpoint.recovery_errors or [])})
        if rebound:
            self._persist_unlocked()
        return results
