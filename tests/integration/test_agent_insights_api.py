from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.main import create_app
def profile_client(app, profile: str) -> TestClient:
    return TestClient(app, headers={
        "Origin": "http://127.0.0.1:5173",
        "X-Development-Token": app.state.session_token,
        "X-Mantis-Profile": profile,
    })


def test_agent_history_memory_and_task_apis_are_profile_scoped(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text("print('workspace')\n", encoding="utf-8")
    app = create_app(
        settings=Settings(), gateway=mock_gateway,
        agent_insights_db_path=tmp_path / "state" / "insights.sqlite3",
        project_memory_db_path=tmp_path / "state" / "project-memory.sqlite3",
    )
    owner = profile_client(app, "owner-profile")
    workspace_id = owner.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path), "trusted": True}).json()["workspace_id"]
    root = app.state.workspace_service.root_for(workspace_id)
    app.state.project_memory.set("owner-profile", root, "Use pytest for Python checks.")
    app.state.agent_insights.record("owner-profile", root, {
        "task_id": "owned-task", "task": "Add a tested helper", "plan": "Added helper", "status": "failed",
        "started_at": "2026-12-14T00:00:00+00:00", "error": "Assertion failed", "modified_files": ["main.py"],
        "verification_status": "failed", "verification_attempts": [{"name": "pytest", "status": "failed", "exit_code": 1}],
    })
    app.state.agent_service.tasks["owned-task"] = {
        "task_id": "owned-task", "workspace_id": workspace_id, "extension_profile_id": "owner-profile", "status": "failed", "progress": [],
    }

    owned = owner.get(f"/api/v1/development/workspaces/{workspace_id}/agent-insights").json()
    assert owned["metrics"]["failed_tasks"] == 1
    assert owned["tasks"][0]["task_id"] == "owned-task"
    assert owner.get(f"/api/v1/development/workspaces/{workspace_id}/project-memory").json()["content"] == "Use pytest for Python checks."

    other = profile_client(app, "other-profile")
    assert other.get(f"/api/v1/development/workspaces/{workspace_id}/agent-insights").json()["tasks"] == []
    assert other.get(f"/api/v1/development/workspaces/{workspace_id}/project-memory").json()["content"] == ""
    assert other.get("/api/v1/development/agent/owned-task").status_code == 404
    assert other.post(f"/api/v1/development/workspaces/{workspace_id}/agent-tasks/owned-task/continue", json={"task_id": "next-task"}).status_code == 404
