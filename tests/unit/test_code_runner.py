import pytest

from backend.services.code_runner import CodeRunner, CodeRunnerError
from backend.services.workspace_service import WorkspaceService


@pytest.mark.asyncio
async def test_code_runner_executes_current_python_buffer(tmp_path):
    file_path = tmp_path / "main.py"
    file_path.write_text("print('workspace-run')", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    result = await CodeRunner(workspace).run(workspace_id, "main.py", "print('buffer-run')")

    assert result["status"] == "success"
    assert "buffer-run" in result["output"]


@pytest.mark.asyncio
async def test_code_runner_rejects_unsupported_language(tmp_path):
    file_path = tmp_path / "main.txt"
    file_path.write_text("not code", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    with pytest.raises(CodeRunnerError, match="Python and JavaScript"):
        await CodeRunner(workspace).run(workspace_id, "main.txt", "not code")
