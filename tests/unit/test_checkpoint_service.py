from backend.services.checkpoint_service import CheckpointService, content_hash
from backend.services.workspace_service import WorkspaceService
from backend.agents.development.schemas import ProposedChange


def test_checkpoint_persists_and_restores_after_service_restart(tmp_path):
    database = tmp_path / "checkpoints.json"
    target = tmp_path / "main.py"
    target.write_text("before", encoding="utf-8")
    first_workspace = WorkspaceService()
    first_id, _ = first_workspace.open_workspace(str(tmp_path))
    first = CheckpointService(first_workspace, database)
    checkpoint = first.apply(first_id, [ProposedChange(path="main.py", change_type="modify", original_hash=content_hash("before"), proposed_content="after")])
    assert target.read_text(encoding="utf-8") == "after"

    second_workspace = WorkspaceService()
    second = CheckpointService(second_workspace, database)
    second.undo(checkpoint.checkpoint_id)
    assert target.read_text(encoding="utf-8") == "before"


def test_checkpoint_can_restore_selected_files_then_remaining_files_after_restart(tmp_path):
    database = tmp_path / "checkpoints.json"
    originals = {"main.py": "main before", "secondary.py": "secondary before"}
    for path, content in originals.items():
        (tmp_path / path).write_text(content, encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = CheckpointService(workspace, database)
    checkpoint = service.apply(workspace_id, [
        ProposedChange(path=path, change_type="modify", original_hash=content_hash(content), proposed_content=f"{path} after")
        for path, content in originals.items()
    ], task_id="multi-file-restore")

    service.undo(checkpoint.checkpoint_id, ["main.py"])
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == originals["main.py"]
    assert (tmp_path / "secondary.py").read_text(encoding="utf-8") == "secondary.py after"
    assert service.inspect(checkpoint.checkpoint_id)["restored_paths"] == ["main.py"]
    assert service.inspect(checkpoint.checkpoint_id)["can_undo"] is True

    restarted_workspace = WorkspaceService()
    restarted_id, _ = restarted_workspace.open_workspace(str(tmp_path))
    restarted = CheckpointService(restarted_workspace, database)
    restarted.undo(checkpoint.checkpoint_id)
    assert restarted.inspect(checkpoint.checkpoint_id)["restored"] is True
    assert {path: (tmp_path / path).read_text(encoding="utf-8") for path in originals} == originals
