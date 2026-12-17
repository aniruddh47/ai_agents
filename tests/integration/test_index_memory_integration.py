from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.main import create_app
from tests.conftest import authorized_client


TestClient = authorized_client


def test_index_refresh_save_delete_and_symbol_api(mock_gateway, tmp_path):
    source = tmp_path / "main.py"
    source.write_text("class Worker:\n    def run(self):\n        return 42\n", encoding="utf-8")
    client = TestClient(create_app(
        settings=Settings(), gateway=mock_gateway,
        code_index_db_path=tmp_path / "state" / "index.sqlite3",
    ))
    workspace_id = client.post(
        "/api/v1/development/workspaces/open",
        json={"workspace_path": str(tmp_path)},
    ).json()["workspace_id"]

    status = client.get(f"/api/v1/development/workspaces/{workspace_id}/index")
    assert status.status_code == 200
    assert status.json()["status"] == "ready"
    assert status.json()["symbol_count"] == 2
    symbols = client.get(
        f"/api/v1/development/workspaces/{workspace_id}/index/symbols",
        params={"query": "Worker"},
    )
    assert symbols.status_code == 200
    assert symbols.json()[0]["kind"] == "class"

    source.write_text("def changed():\n    return 7\n", encoding="utf-8")
    saved = client.post(
        f"/api/v1/development/workspaces/{workspace_id}/file",
        json={"path": "main.py", "content": source.read_text(encoding="utf-8")},
    )
    assert saved.status_code == 200
    assert client.get(
        f"/api/v1/development/workspaces/{workspace_id}/index/symbols",
        params={"query": "changed"},
    ).json()[0]["name"] == "changed"

    deleted = client.post(
        f"/api/v1/development/workspaces/{workspace_id}/delete",
        json={"path": "main.py"},
    )
    assert deleted.status_code == 200
    assert client.get(f"/api/v1/development/workspaces/{workspace_id}/index").json()["file_count"] == 0


def test_memory_api_is_approval_gated_and_workspace_scoped(mock_gateway, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    client = TestClient(create_app(
        settings=Settings(), gateway=mock_gateway,
        memory_db_path=tmp_path / "state" / "memory.sqlite3",
    ))
    first_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    other_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(other)}).json()["workspace_id"]
    payload = {"action": "add", "fact": "Use pytest -q", "reason": "Project convention."}

    proposed = client.post(f"/api/v1/development/workspaces/{first_id}/memory/proposals", json=payload)
    assert proposed.status_code == 200
    proposal_id = proposed.json()["proposal_id"]
    assert not (tmp_path / ".mantis" / "memory.md").exists()
    assert client.get(f"/api/v1/development/workspaces/{other_id}/memory").json()["entries"] == []

    approved = client.post(f"/api/v1/development/workspaces/{first_id}/memory/proposals/{proposal_id}/approve")
    assert approved.status_code == 200
    assert client.get(f"/api/v1/development/workspaces/{first_id}/memory").json()["entries"] == ["Use pytest -q"]
    duplicate = client.post(f"/api/v1/development/workspaces/{first_id}/memory/proposals", json=payload)
    assert duplicate.status_code == 409


def test_indexed_context_is_retrieved_before_mock_gateway_call(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text("def indexed_answer():\n    return 'indexed-context'\n", encoding="utf-8")
    client = TestClient(create_app(
        settings=Settings(), gateway=mock_gateway,
        code_index_db_path=tmp_path / "state" / "index.sqlite3",
    ))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    context, files = client.app.state.context_service.build_context(
        workspace_id, context_refs=["@workspace"], query="indexed_context",
    )
    assert "INDEXED CODE:" in context
    assert "main.py" in files
    response = client.post("/api/v1/development/chat", json={
        "task_id": "indexed-context-chat",
        "task": "Where is indexed_answer?",
        "mode": "ask",
        "workspace_id": workspace_id,
        "context_refs": ["@workspace"],
    })
    assert response.status_code == 200
    assert any(
        "INDEXED CODE:" in message.get("content", "")
        for call in mock_gateway.provider.calls
        for message in call.messages
        if isinstance(message, dict)
    )


def test_sqlite_is_default_and_postgres_selection_is_explicit():
    assert Settings().database_backend == "sqlite"
