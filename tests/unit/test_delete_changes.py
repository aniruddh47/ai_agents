import pytest

from backend.agents.development.router import IntentRouter
from backend.agents.development.schemas import ProposedChange
from backend.services.checkpoint_service import CheckpointService, content_hash
from backend.services.workspace_service import WorkspaceService


@pytest.mark.asyncio
async def test_delete_request_is_routed_to_edit_intent():
    decision = await IntentRouter().classify(
        r"D:\\ai_agents\\scripts\\ani.py and andy.py delete these files",
        use_model=False,
    )
    assert decision.intent == "small_edit"


def test_delete_change_is_approved_and_undoable(tmp_path):
    target = tmp_path / "remove-me.py"
    original = "print('keep me recoverable')\n"
    target.write_text(original, encoding="utf-8")

    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    checkpoints = CheckpointService(workspace, tmp_path / "checkpoints.json")
    change = ProposedChange(
        path="remove-me.py",
        change_type="delete",
        original_hash=content_hash(original),
        proposed_content="",
    )

    checkpoint = checkpoints.apply(workspace_id, [change], task_id="delete-test")
    assert not target.exists()

    checkpoints.undo(checkpoint.checkpoint_id)
    assert target.read_text(encoding="utf-8") == original
