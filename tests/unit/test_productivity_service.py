from backend.services.productivity_service import ProductivityService
from backend.services.workspace_service import WorkspaceService


def service_for(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    return workspace, workspace_id, ProductivityService(workspace)


def test_templates_create_files_and_detect_manifests(tmp_path):
    (tmp_path / "requirements.txt").write_text("fastapi==1.0\n# comment\n", encoding="utf-8")
    workspace, workspace_id, service = service_for(tmp_path)
    created = service.create_template(workspace_id, "python-cli", "sample")
    assert "sample/main.py" in created
    manifests = service.dependencies(workspace_id)
    assert manifests[0]["dependencies"] == ["fastapi==1.0"]
    assert (tmp_path / "sample" / "main.py").exists()


def test_todo_scan_is_workspace_scoped(tmp_path):
    (tmp_path / "main.py").write_text("# TODO: add validation\n# FIXME: test this\n", encoding="utf-8")
    _, workspace_id, service = service_for(tmp_path)
    todos = service.todos(workspace_id)
    assert [(item["kind"], item["line"]) for item in todos] == [("TODO", 1), ("FIXME", 2)]
