import json

from backend.services.task_service import TaskService
from backend.services.workspace_service import WorkspaceService


def test_task_service_discovers_configured_and_safe_tasks(tmp_path):
    (tmp_path / ".mantis").mkdir()
    (tmp_path / ".mantis" / "tasks.json").write_text(json.dumps({"tasks": [
        {"label": "Tests", "command": "python", "args": ["-m", "pytest"]},
        {"label": "Unsafe", "command": "powershell -Command Remove-Item *"},
    ]}), encoding="utf-8")
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"build": "tsc"}}), encoding="utf-8")
    (tmp_path / "tests").mkdir()
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    tasks = TaskService(workspace).list(workspace_id)
    labels = {task["label"] for task in tasks}
    assert "Tests" in labels
    assert "npm: build" in labels
    assert "Unsafe" not in labels
