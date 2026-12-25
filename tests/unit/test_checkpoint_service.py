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
