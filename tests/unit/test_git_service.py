import subprocess

import pytest

from backend.services.git_service import GitService
from backend.services.checkpoint_service import CheckpointService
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


@pytest.mark.asyncio
async def test_git_service_phase_four_operations_are_safe_and_grouped(tmp_path):
    def git(*args: str) -> str:
        result = subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)
        return result.stdout

    git("init", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Mantis Test")
    (tmp_path / "main.py").write_text("print('initial')\n", encoding="utf-8")
    git("add", "main.py")
    git("commit", "-m", "initial")

    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    checkpoints = CheckpointService(workspace, tmp_path / "checkpoints.json")
    service = GitService(workspace, checkpoints)

    (tmp_path / "main.py").write_text("print('changed')\n", encoding="utf-8")
    (tmp_path / "new.py").write_text("print('new')\n", encoding="utf-8")
    status = await service.status(workspace_id)
    assert {item["path"] for item in status["changes"]} == {"main.py"}
    assert {item["path"] for item in status["untracked"]} == {"new.py"}
    assert "changed" in await service.diff(workspace_id, scope="working")

    await service.stage_all(workspace_id)
    assert {item["path"] for item in (await service.status(workspace_id))["staged"]} == {"main.py", "new.py"}
    assert "new.py" in await service.diff(workspace_id, scope="staged")
    await service.commit(workspace_id, "add new implementation")
    assert (await service.history(workspace_id))[0]["message"] == "add new implementation"

    await service.create_branch(workspace_id, "feature/test")
    await service.checkout(workspace_id, "main")
    await service.delete_branch(workspace_id, "feature/test")

    (tmp_path / "main.py").write_text("print('discard me')\n", encoding="utf-8")
    checkpoint_id = await service.discard(workspace_id, ["main.py"])
    assert checkpoint_id
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('changed')\n"
    checkpoints.undo(checkpoint_id)
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('discard me')\n"


@pytest.mark.asyncio
async def test_git_service_rejects_flags_and_unsafe_refs(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = GitService(workspace)
    with pytest.raises(Exception):
        await service.stage(workspace_id, ["--output=/tmp/leak"])
    with pytest.raises(Exception):
        await service.checkout(workspace_id, "../outside")


@pytest.mark.asyncio
async def test_git_service_reports_diff_statistics_and_branch_comparison(tmp_path):
    def git(*args: str) -> str:
        result = subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)
        return result.stdout

    git("init", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Mantis Test")
    (tmp_path / "main.py").write_text("BASE = 1\n", encoding="utf-8")
    git("add", "main.py")
    git("commit", "-m", "base")
    git("switch", "-c", "feature/extra")
    (tmp_path / "feature.py").write_text("FEATURE = True\n", encoding="utf-8")
    git("add", "feature.py")
    git("commit", "-m", "add feature")

    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = GitService(workspace)
    comparison = await service.compare_branches(workspace_id, "main", "feature/extra")
    assert "feature.py" in comparison

    (tmp_path / "main.py").write_text("BASE = 2\n", encoding="utf-8")
    stats = await service.diff_stat(workspace_id, "working")
    assert "main.py" in stats
    assert "1 file changed" in stats
