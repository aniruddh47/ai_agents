from backend.agents.development.schemas import ChangeSet, ProposedChange
from backend.core.config import Settings, get_model_catalog
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_service import AgentService
from backend.services.agent_task_store import AgentTaskStore
from backend.services.edit_service import EditService
from backend.services.run_store import RunStore
from backend.services.workspace_service import WorkspaceService


def test_agent_task_and_change_set_survive_service_restart(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    storage = AgentTaskStore(tmp_path / "agent-tasks.sqlite3")
    gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0), catalog=get_model_catalog())
    changes = ChangeSet(
        task_id="persistent-task",
        workspace_id=workspace_id,
        instruction="Update main.py",
        summary="A staged change",
        changes=[ProposedChange(path="main.py", change_type="modify", proposed_content="print(1)\n")],
        model_used="openai/gpt-oss-20b",
        usage={},
        latency_ms=1,
    )
    first = AgentService(gateway, workspace, EditService(gateway, workspace), task_store=storage)
    first.tasks["persistent-task"] = {
        "task_id": "persistent-task",
        "conversation_id": "conversation-1",
        "workspace_id": workspace_id,
        "status": "pending_approval",
        "progress": ["Waiting for approval"],
        "plan": "",
        "change_set": changes,
        "model_profile": "reasoning",
    }
    first._save("persistent-task")

    second = AgentService(gateway, workspace, EditService(gateway, workspace), task_store=AgentTaskStore(tmp_path / "agent-tasks.sqlite3"))
    restored = second.get("persistent-task")

    assert restored is not None
    assert restored.status == "pending_approval"
    assert restored.conversation_id == "conversation-1"
    assert restored.changes is not None
    assert restored.changes.changes[0].path == "main.py"


def test_stale_pause_or_resume_cannot_restart_pending_approval(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    task_db = tmp_path / "agent-tasks.sqlite3"
    run_db = tmp_path / "runs.sqlite3"
    gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0), catalog=get_model_catalog())
    changes = ChangeSet(
        task_id="approval-task",
        workspace_id=workspace_id,
        instruction="Update main.py",
        summary="A staged change",
        changes=[ProposedChange(path="main.py", change_type="modify", proposed_content="print(2)\n")],
        model_used="openai/gpt-oss-20b",
        usage={},
        latency_ms=1,
    )
    service = AgentService(
        gateway,
        workspace,
        EditService(gateway, workspace),
        task_store=AgentTaskStore(task_db),
        run_store=RunStore(run_db),
    )
    service.tasks["approval-task"] = {
        "task_id": "approval-task",
        "workspace_id": workspace_id,
        "workspace_path": str(tmp_path),
        "task": "Update main.py",
        "status": "pending_approval",
        "progress": ["Waiting for approval"],
        "plan": "",
        "change_set": changes,
        "model_profile": "reasoning",
    }
    service._save("approval-task")

    paused = service.pause("approval-task")
    resumed = service.resume("approval-task")

    assert paused.status == "pending_approval"
    assert resumed.status == "pending_approval"
    assert service.run_store.status("approval-task") == "waiting_for_approval"


def test_agent_history_for_unknown_workspace_is_empty_not_server_error():
    from fastapi.testclient import TestClient
    from backend.main import create_app

    app = create_app(settings=Settings(groq_api_key=None), gateway=ModelGateway(MockProvider()))
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/development/agent/history",
            params={"workspace_id": "stale-workspace"},
            headers={"X-Development-Token": app.state.session_token},
        )

    assert response.status_code == 200
    assert response.json() == []
