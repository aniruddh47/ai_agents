from pathlib import Path

import pytest

from backend.services.workspace_service import WorkspaceError, WorkspaceService


def test_workspace_policy_allows_descendants_and_rejects_outside(tmp_path: Path) -> None:
    allowed = tmp_path / "projects"
    child = allowed / "sample"
    outside = tmp_path / "private"
    child.mkdir(parents=True)
    outside.mkdir()

    service = WorkspaceService([allowed])
    workspace_id, root = service.open_workspace(str(child))
    assert root == child.resolve()
    assert service.root_for(workspace_id) == child.resolve()

    with pytest.raises(WorkspaceError, match="configured Mantis workspace roots") as error:
        service.open_workspace(str(outside))
    assert error.value.code == "workspace_not_authorized"


def test_workspace_policy_is_optional_for_existing_local_development_flow(tmp_path: Path) -> None:
    service = WorkspaceService()
    workspace_id, root = service.open_workspace(str(tmp_path))
    assert workspace_id
    assert root == tmp_path.resolve()
