import subprocess

import pytest

from backend.services.git_service import GitService
from backend.services.workspace_service import WorkspaceService


@pytest.mark.asyncio
async def test_git_service_reports_diff_and_stages_file(tmp_path):
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)

    git("init", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Mantis Test")
    (tmp_path / "main.py").write_text("print('one')\n", encoding="utf-8")
    git("add", "main.py")
    git("commit", "-m", "initial")
    (tmp_path / "main.py").write_text("print('two')\n", encoding="utf-8")

    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = GitService(workspace)
    status = await service.status(workspace_id)
    diff = await service.diff(workspace_id)

    assert status["is_repository"] is True
    assert status["branch"] == "main"
    assert status["files"][0]["path"] == "main.py"
    assert "print('two')" in diff
    await service.stage(workspace_id, ["main.py"])
    staged = await service.status(workspace_id)
    assert staged["files"][0]["index"] == "M"
