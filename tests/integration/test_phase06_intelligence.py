from __future__ import annotations

import json
import time

from backend.agents.development.schemas import ConversationMessage, ConversationMessageRequest
from backend.core.config import Settings
from backend.main import create_app
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_loop import AgentLoop
from backend.services.edit_service import EditService
from backend.services.workspace_service import WorkspaceService
from tests.conftest import authorized_client


TestClient = authorized_client


def test_persisted_conversation_reaches_model_without_current_prompt_duplication(tmp_path):
    (tmp_path / "main.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
    provider = MockProvider(response_text="grounded answer")
    gateway = ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=None)
    client = TestClient(create_app(settings=Settings(), gateway=gateway, conversation_db_path=tmp_path / "conversation.sqlite3"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    conversation = client.post("/api/v1/development/conversations", json={"title": "Continuity", "workspace_id": workspace_id}).json()
    client.post(f"/api/v1/development/conversations/{conversation['conversation_id']}/messages", json={"role": "user", "content": "Keep the existing design."})
    client.post(f"/api/v1/development/conversations/{conversation['conversation_id']}/messages", json={"role": "assistant", "content": "I will preserve it."})

    response = client.post("/api/v1/development/chat", json={
        "task_id": "continuity",
        "task": "What does main.py do now?",
        "mode": "ask",
        "workspace_id": workspace_id,
        "conversation_id": conversation["conversation_id"],
        "current_file": "main.py",
    })
    assert response.status_code == 200
    request_messages = provider.calls[-1].messages
    contents = [str(message.get("content", "")) for message in request_messages]
    assert any("Keep the existing design." in content for content in contents)
    assert sum("What does main.py do now?" in content for content in contents) == 1


def test_approved_memory_is_automatically_ranked_and_unrelated_facts_are_omitted(tmp_path):
    mantis = tmp_path / ".mantis"
    mantis.mkdir()
    (mantis / "memory.md").write_text(
        "# Mantis Project Memory\n\n"
        "- Frontend uses React Native, Expo and Material Design 3.\n"
        "- Production database is PostgreSQL with daily backups.\n",
        encoding="utf-8",
    )
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    from backend.services.code_index_service import CodeIndexService
    from backend.services.context_service import ContextService
    from backend.services.memory_service import MemoryService

    memory = MemoryService(workspace, tmp_path / "memory.sqlite3")
    context_service = ContextService(workspace, CodeIndexService(workspace, tmp_path / "index.sqlite3"))
    context_service.set_memory_service(memory)
    context, _ = context_service.build_context(workspace_id, query="Create a React settings screen")
    assert "React Native" in context
    assert "PostgreSQL" not in context


def test_search_symbols_is_registered_and_returns_current_authorized_results(tmp_path):
    source = tmp_path / "main.py"
    source.write_text("class Worker:\n    def run(self):\n        return 1\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    from backend.services.code_index_service import CodeIndexService

    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    index.refresh(workspace_id)
    gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace), code_index=index)
    result = loop._dispatch(workspace_id, {}, "search_symbols", {"query": "run", "kind": "method", "max_results": 5}, [])
    assert result["count"] == 1
    assert result["symbols"][0]["path"] == "main.py"
    assert result["symbols"][0]["container"] == "Worker"


def test_symbol_fallback_excludes_sensitive_files(tmp_path):
    (tmp_path / "safe.py").write_text("def visible():\n    return True\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=hidden\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0))
    loop = AgentLoop(gateway, workspace, EditService(gateway, workspace), code_index=None)
    result = loop._dispatch(workspace_id, {}, "search_symbols", {"query": "visible"}, [])
    assert result["symbols"][0]["path"] == "safe.py"
    assert all(item["path"] != ".env" for item in result["symbols"])


def test_applied_changes_remain_unverified_until_an_actual_check_runs(tmp_path):
    source = tmp_path / "main.py"
    source.write_text("print('old')\n", encoding="utf-8")
    (tmp_path / "verify.py").write_text("print('verified')\n", encoding="utf-8")
    responses = [
        {"tool_calls": [{"id": "edit", "type": "function", "function": {"name": "edit_file", "arguments": json.dumps({"path": "main.py", "old_str": "old", "new_str": "new"})}}]},
        {"tool_calls": [{"id": "finish", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"summary": "Updated output."})}}]},
    ]
    gateway = ModelGateway(MockProvider(scripted_responses=responses), settings=Settings(model_max_retries=0))
    client = TestClient(create_app(settings=Settings(), gateway=gateway, run_db_path=tmp_path / "runs.sqlite3"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    started = client.post("/api/v1/development/agent/start", json={"task_id": "verify-task", "workspace_id": workspace_id, "task": "Update output"})
    assert started.status_code == 200
    for _ in range(100):
        current = client.get("/api/v1/development/agent/verify-task").json()
        if current["status"] == "pending_approval":
            break
        time.sleep(0.01)
    approved = client.post("/api/v1/development/agent/verify-task/approve", json={"paths": []})
    assert approved.status_code == 200
    assert approved.json()["verification_status"] == "pending"
    verified = client.post("/api/v1/development/agent/verify-task/verify", json={"command": ["python", "verify.py"]})
    assert verified.status_code == 200
    assert verified.json()["verification_status"] == "verified"
    assert verified.json()["verification_evidence"][0]["exit_code"] == 0
