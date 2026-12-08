import json

from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.core.schemas import ModelResponse, TokenUsage
from backend.main import create_app


def test_mantis_development_routes(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text("print('hello')", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    assert client.get("/api/v1/development/health").json()["agent_id"] == "A06"
    capabilities = client.get("/api/v1/development/capabilities").json()
    assert capabilities["model_id"] == "openai/gpt-oss-20b"
    assert capabilities["autonomous_editing"] is False

    workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    assert workspace.status_code == 200
    workspace_id = workspace.json()["workspace_id"]
    assert any(item["path"] == "main.py" for item in workspace.json()["files"])

    read = client.get(f"/api/v1/development/workspaces/{workspace_id}/file", params={"path": "main.py"})
    assert read.status_code == 200
    assert read.json()["language"] == "python"
    saved = client.post(
        f"/api/v1/development/workspaces/{workspace_id}/file",
        json={"path": "main.py", "content": "print('updated')"},
    )
    assert saved.status_code == 200

    chat = client.post(
        "/api/v1/development/chat",
        json={
            "task_id": "mantis-test",
            "task": "Explain the active file.",
            "mode": "ask",
            "workspace_id": workspace_id,
            "current_file": "main.py",
            "context_refs": ["@file:main.py"],
        },
    )
    assert chat.status_code == 200
    assert chat.json()["model_used"] == "openai/gpt-oss-20b"


def test_mantis_blocks_unavailable_modes(mock_gateway):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    response = client.post("/api/v1/development/chat", json={"task_id": "edit-test", "task": "Edit a file", "mode": "edit"})
    assert response.status_code == 501


def test_mantis_terminal_executes_user_command_in_workspace(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = workspace.json()["workspace_id"]
    with client.websocket_connect(f"/api/v1/development/workspaces/{workspace_id}/terminal") as socket:
        socket.send_text(json.dumps({"type": "input", "data": "Write-Output terminal-ok\r\n"}))
        received = ""
        for _ in range(10):
            message = json.loads(socket.receive_text())
            received += message.get("data", "")
            if "terminal-ok" in received:
                break
        assert "terminal-ok" in received
        socket.send_text(json.dumps({"type": "close"}))


def test_mantis_workspace_preview_and_exclusion_toggle(mock_gateway, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('preview')", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("plain text", encoding="utf-8")
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\nsynthetic")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "ignored.js").write_text("ignored", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("ignored-folder\n", encoding="utf-8")
    (tmp_path / "ignored-folder").mkdir()
    (tmp_path / "ignored-folder" / "ignored.txt").write_text("ignored", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = workspace.json()["workspace_id"]
    paths = {item["path"] for item in workspace.json()["files"]}
    assert "src/main.py" in paths
    assert "node_modules/ignored.js" not in paths
    assert "ignored-folder/ignored.txt" not in paths

    excluded = client.get(f"/api/v1/development/workspaces/{workspace_id}/files", params={"include_excluded": True})
    assert excluded.status_code == 200
    assert "node_modules/ignored.js" in {item["path"] for item in excluded.json()}

    image = client.get(f"/api/v1/development/workspaces/{workspace_id}/preview", params={"path": "image.png"})
    assert image.status_code == 200
    assert image.json()["kind"] == "image"
    assert image.json()["content"].startswith("data:image/png;base64,")

    text = client.get(f"/api/v1/development/workspaces/{workspace_id}/preview", params={"path": "notes.txt"})
    assert text.json()["kind"] == "text"
    assert text.json()["content"] == "plain text"


class StructuredEditGateway:
    async def complete(self, messages, **kwargs):
        return ModelResponse(
            model_used="openai/gpt-oss-20b",
            content="{}",
            structured_data={
                "summary": "Update the sample output",
                "changes": [{
                    "path": "main.py",
                    "change_type": "modify",
                    "original_hash": None,
                    "proposed_content": "print('edited')",
                    "explanation": "Update the message",
                }],
            },
            usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
            latency_ms=1,
        )


def test_mantis_edit_proposal_requires_approval_and_supports_undo(tmp_path):
    (tmp_path / "main.py").write_text("print('original')", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=StructuredEditGateway()))
    workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = workspace.json()["workspace_id"]
    proposal = client.post("/api/v1/development/edit/propose", json={"task_id": "edit-1", "workspace_id": workspace_id, "task": "Update output", "current_file": "main.py"})
    assert proposal.status_code == 200
    assert proposal.json()["status"] == "pending"
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('original')"
    applied = client.post("/api/v1/development/edit/edit-1/apply", json={"paths": []})
    assert applied.status_code == 200
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('edited')"
    undone = client.post("/api/v1/development/edit/edit-1/undo", json={})
    assert undone.status_code == 200
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('original')"


def test_mantis_agent_mode_inspects_and_waits_for_approval(tmp_path):
    (tmp_path / "main.py").write_text("print('original')", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=StructuredEditGateway()))
    workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = workspace.json()["workspace_id"]
    result = client.post("/api/v1/development/agent/start", json={"task_id": "agent-1", "workspace_id": workspace_id, "task": "Update output", "current_file": "main.py"})
    assert result.status_code == 200
    assert result.json()["status"] == "pending_approval"
    assert "Inspecting repository" in result.json()["progress"]
    approved = client.post("/api/v1/development/agent/agent-1/approve", json={"paths": []})
    assert approved.status_code == 200
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('edited')"
