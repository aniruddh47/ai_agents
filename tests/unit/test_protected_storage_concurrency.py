from __future__ import annotations

import hashlib
import multiprocessing as mp
import os
from pathlib import Path

import pytest

from backend.agents.development.schemas import ProposedChange
from backend.services.checkpoint_service import CheckpointService
from backend.services.protected_storage import (
    ProtectedStorageError,
    _fallback_key,
    decode_protected_text,
    encode_protected_text,
)
from backend.services.workspace_service import WorkspaceService


def _key_worker(local_app_data: str, barrier, output) -> None:
    os.environ["LOCALAPPDATA"] = local_app_data
    barrier.wait()
    try:
        value = _fallback_key()
        output.put(("ok", hashlib.sha256(value).hexdigest()))
    except Exception as exc:  # noqa: BLE001 - worker diagnostic
        output.put((type(exc).__name__, str(exc)))


def _checkpoint_worker(storage: str, workspace_path: str, task_id: str, barrier, output) -> None:
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(workspace_path)
    service = CheckpointService(workspace, storage)
    barrier.wait()
    try:
        checkpoint = service.create(
            workspace_id,
            [
                ProposedChange(
                    path=f"{task_id}.py",
                    change_type="create",
                    proposed_content=f"{task_id}\n",
                )
            ],
            task_id=task_id,
        )
        output.put(("ok", checkpoint.checkpoint_id))
    except Exception as exc:  # noqa: BLE001 - worker diagnostic
        output.put((type(exc).__name__, str(exc)))


def test_key_creation_race_returns_one_shared_key(tmp_path, monkeypatch):
    local_app_data = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    context = mp.get_context("spawn")
    barrier = context.Barrier(2)
    output = context.Queue()
    processes = [
        context.Process(target=_key_worker, args=(str(local_app_data), barrier, output))
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(10)
    results = [output.get(timeout=2) for _ in processes]
    assert all(process.exitcode == 0 for process in processes)
    assert all(result[0] == "ok" for result in results), results
    assert len({result[1] for result in results}) == 1


def test_mismatched_key_and_file_reports_exact_authentication_error(tmp_path, monkeypatch):
    local_app_data = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setattr("backend.services.protected_storage._DPAPI_UNAVAILABLE", True)
    key_path = local_app_data / "Mantis" / "state.key"
    key_path.parent.mkdir(parents=True)
    key_path.write_bytes(os.urandom(32))
    encoded = encode_protected_text("checkpoint payload")
    key_path.write_bytes(os.urandom(32))

    with pytest.raises(ProtectedStorageError, match="could not be authenticated"):
        decode_protected_text(encoded)


def test_concurrent_checkpoint_saves_preserve_both_checkpoints(tmp_path, monkeypatch):
    local_app_data = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    workspace_path = tmp_path / "workspace"
    workspace_path.mkdir()
    storage = tmp_path / "checkpoints.json"
    context = mp.get_context("spawn")
    barrier = context.Barrier(2)
    output = context.Queue()
    processes = [
        context.Process(
            target=_checkpoint_worker,
            args=(str(storage), str(workspace_path), task_id, barrier, output),
        )
        for task_id in ("task-one", "task-two")
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(15)
    results = [output.get(timeout=2) for _ in processes]
    assert all(process.exitcode == 0 for process in processes)
    assert all(result[0] == "ok" for result in results), results

    restored = CheckpointService(WorkspaceService(), storage)
    task_ids = {checkpoint.task_id for checkpoint in restored._checkpoints.values()}
    assert task_ids == {"task-one", "task-two"}