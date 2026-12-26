import json
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.core.schemas import ModelResponse, TokenUsage
from backend.main import create_app
from tests.conftest import authorized_client

TestClient = authorized_client


def test_mantis_development_routes(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text("print('hello')", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    assert client.get("/api/v1/development/health").json()["agent_id"] == "A06"
    capabilities = client.get("/api/v1/development/capabilities").json()
    assert capabilities["model_id"] == mock_gateway.model_id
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

    coding = client.post(
        "/api/v1/development/chat",
        json={"task_id": "coding-flow", "task": "Add validation to main.py", "mode": "ask", "workspace_id": workspace_id, "current_file": "main.py"},
    )
    assert coding.status_code == 200
    assert coding.json()["metadata"]["workflow"] == "propose_edit"

    testing = client.post(
        "/api/v1/development/chat",
        json={"task_id": "testing-flow", "task": "Generate tests for main.py", "mode": "ask", "workspace_id": workspace_id, "current_file": "main.py"},
    )
    assert testing.status_code == 200
    assert testing.json()["metadata"]["workflow"] == "generate_tests"


def test_mantis_persistent_code_index_api(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text(
        "class Worker:\n"
        "    def run(self):\n"
        "        return 42\n",
        encoding="utf-8",
    )
    database = tmp_path / "code-index.sqlite3"
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway, code_index_db_path=database))
    workspace_id = client.post(
        "/api/v1/development/workspaces/open",
        json={"workspace_path": str(tmp_path)},
    ).json()["workspace_id"]

    status = client.get(f"/api/v1/development/workspaces/{workspace_id}/index")
    assert status.status_code == 200
    assert status.json()["status"] == "ready"
    assert status.json()["file_count"] == 1
    assert status.json()["symbol_count"] == 2

    symbols = client.get(
        f"/api/v1/development/workspaces/{workspace_id}/index/symbols",
        params={"query": "Worker"},
    )
    assert symbols.status_code == 200
    assert symbols.json()[0]["kind"] == "class"

    results = client.post(
        f"/api/v1/development/workspaces/{workspace_id}/search",
        json={"query": "return 42"},
    )
    assert results.status_code == 200
    assert results.json()[0]["path"] == "main.py"

    reopened = TestClient(create_app(settings=Settings(), gateway=mock_gateway, code_index_db_path=database))
    reopened_workspace = reopened.post(
        "/api/v1/development/workspaces/open",
        json={"workspace_path": str(tmp_path)},
    ).json()["workspace_id"]
    assert reopened.get(f"/api/v1/development/workspaces/{reopened_workspace}/index").json()["file_count"] == 1


def test_mantis_memory_proposal_approval_api(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway, memory_db_path=tmp_path / "memory.sqlite3"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]

    proposed = client.post(
        f"/api/v1/development/workspaces/{workspace_id}/memory/proposals",
        json={
            "action": "add",
            "fact": "Use pytest -q for tests",
            "reason": "Documented in the project setup.",
        },
    )
    assert proposed.status_code == 200
    proposal_id = proposed.json()["proposal_id"]
    assert proposed.json()["status"] == "pending"
    assert (tmp_path / ".mantis" / "memory.md").exists() is False

    approved = client.post(
        f"/api/v1/development/workspaces/{workspace_id}/memory/proposals/{proposal_id}/approve"
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert "- Use pytest -q for tests" in (tmp_path / ".mantis" / "memory.md").read_text(encoding="utf-8")

    state = client.get(f"/api/v1/development/workspaces/{workspace_id}/memory")
    assert state.status_code == 200
    assert state.json()["entries"] == ["Use pytest -q for tests"]
    assert state.json()["proposals"] == []


def test_mantis_memory_rejects_secret_and_duplicate(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway, memory_db_path=tmp_path / "memory.sqlite3"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    payload = {"action": "add", "fact": "Use pytest -q", "reason": "Documented."}
    assert client.post(f"/api/v1/development/workspaces/{workspace_id}/memory/proposals", json=payload).status_code == 200
    duplicate = client.post(f"/api/v1/development/workspaces/{workspace_id}/memory/proposals", json=payload)
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "memory_duplicate"
    secret = client.post(
        f"/api/v1/development/workspaces/{workspace_id}/memory/proposals",
        json={"action": "add", "fact": "password=secret-value", "reason": "Observed."},
    )
    assert secret.status_code == 400
    assert secret.json()["detail"]["code"] == "memory_secret"


def test_mantis_blocks_unavailable_modes(mock_gateway):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    response = client.post("/api/v1/development/chat", json={"task_id": "edit-test", "task": "Edit a file", "mode": "edit"})
    assert response.status_code == 501


def test_edit_mode_does_not_turn_chat_into_a_file_change(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    response = client.post(
        "/api/v1/development/edit/propose",
        json={"task_id": "chat-edit", "workspace_id": workspace_id, "task": "good"},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "no_edit_requested"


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


def test_mantis_stream_run_returns_live_output_and_exit(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    (tmp_path / "main.py").write_text("print('run-stream-ok', flush=True)", encoding="utf-8")
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    with client.websocket_connect(f"/api/v1/development/workspaces/{workspace_id}/run/stream") as socket:
        socket.send_text(json.dumps({"path": "main.py", "content": "print('run-stream-ok', flush=True)"}))
        events = []
        for _ in range(10):
            event = json.loads(socket.receive_text())
            events.append(event)
            if event.get("type") == "exit":
                break
    assert any(event.get("type") == "output" and "run-stream-ok" in event.get("data", "") for event in events)
    assert events[-1]["type"] == "exit"
    assert events[-1]["status"] == "success"


def test_mantis_stream_run_accepts_stdin(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    (tmp_path / "main.py").write_text("value = input('Value: ')\nprint(f'got={value}', flush=True)\n", encoding="utf-8")
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    with client.websocket_connect(f"/api/v1/development/workspaces/{workspace_id}/run/stream") as socket:
        socket.send_text(json.dumps({"path": "main.py", "content": "value = input('Value: ')\nprint(f'got={value}', flush=True)\n"}))
        events = []
        for _ in range(10):
            event = json.loads(socket.receive_text())
            events.append(event)
            if event.get("type") == "output" and "Value:" in event.get("data", ""):
                socket.send_text(json.dumps({"type": "input", "data": "42\n"}))
            if event.get("type") == "exit":
                break
    assert any(event.get("type") == "output" and "got=42" in event.get("data", "") for event in events)
    assert events[-1]["type"] == "exit"
    assert events[-1]["status"] == "success"


def test_mantis_configured_task_streams_output(mock_gateway, tmp_path):
    (tmp_path / ".mantis").mkdir()
    (tmp_path / ".mantis" / "tasks.json").write_text(json.dumps({"tasks": [{"label": "Synthetic task", "command": "python", "args": ["-c", "print('task-ok')"]}]}), encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    assert client.get(f"/api/v1/development/workspaces/{workspace_id}/tasks").json()[0]["label"] == "Synthetic task"
    with client.websocket_connect(f"/api/v1/development/workspaces/{workspace_id}/tasks/run") as socket:
        socket.send_text(json.dumps({"task": "Synthetic task"}))
        events = []
        for _ in range(10):
            event = json.loads(socket.receive_text())
            events.append(event)
            if event.get("type") == "exit":
                break
    assert any("task-ok" in event.get("data", "") for event in events)
    assert events[-1]["status"] == "success"


def test_mantis_stream_run_stops_a_timeout(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text("while True: pass", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    client.app.state.execution_service.timeout_seconds = 0.2
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    with client.websocket_connect(f"/api/v1/development/workspaces/{workspace_id}/run/stream") as socket:
        socket.send_text(json.dumps({"path": "main.py", "content": "while True: pass"}))
        events = []
        for _ in range(6):
            event = json.loads(socket.receive_text())
            events.append(event)
            if event.get("type") == "exit":
                break
    assert any(event["type"] == "timeout" for event in events)
    assert events[-1]["type"] == "exit"
    assert events[-1]["status"] == "stopped"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell stdin behavior is under test")
def test_mantis_terminal_executes_xterm_enter_in_powershell(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = workspace.json()["workspace_id"]
    with client.websocket_connect(f"/api/v1/development/workspaces/{workspace_id}/terminal") as socket:
        socket.send_text("not-json")
        malformed = json.loads(socket.receive_text())
        assert malformed["type"] == "error"
        socket.send_text(json.dumps({"type": "input", "data": "echo mantis-test\r"}))
        received = ""
        for _ in range(20):
            message = json.loads(socket.receive_text())
            received += message.get("data", "")
            if "mantis-test" in received:
                break
        assert "mantis-test" in received
        socket.send_text(json.dumps({"type": "close"}))


def test_mantis_workspace_preview_and_exclusion_toggle(mock_gateway, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('preview')", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("plain text", encoding="utf-8")
    (tmp_path / "ignored.log").write_text("ignored", encoding="utf-8")
    (tmp_path / "keep.log").write_text("keep", encoding="utf-8")
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\nsynthetic")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "ignored.js").write_text("ignored", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("ignored-folder\n*.log\n!keep.log\n", encoding="utf-8")
    (tmp_path / "ignored-folder").mkdir()
    (tmp_path / "ignored-folder" / "ignored.txt").write_text("ignored", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = workspace.json()["workspace_id"]
    paths = {item["path"] for item in workspace.json()["files"]}
    assert "src/main.py" in paths
    assert "node_modules/ignored.js" not in paths
    assert "ignored-folder/ignored.txt" not in paths
    assert "ignored.log" not in paths
    assert "keep.log" in paths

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


def test_mantis_search_options_and_checkpointed_replace(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text("needle = 1\nneedles = 2\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("needle = 3\n", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    results = client.post(f"/api/v1/development/workspaces/{workspace_id}/search", json={"query": "needle", "whole_word": True, "include_globs": ["*.py"]})
    assert results.status_code == 200
    assert [(item["path"], item["line"]) for item in results.json()] == [("main.py", 1)]
    replaced = client.post(f"/api/v1/development/workspaces/{workspace_id}/search/replace", json={"query": "needle", "replacement": "value", "whole_word": True})
    assert replaced.status_code == 200
    assert replaced.json()["total_replacements"] == 2
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "value = 1\nneedles = 2\n"
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "value = 3\n"
    client.app.state.checkpoint_service.undo(replaced.json()["checkpoint_id"])
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "needle = 1\nneedles = 2\n"


def test_mantis_workspace_watch_accepts_disconnect(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    with client.websocket_connect(f"/api/v1/development/workspaces/{workspace_id}/watch"):
        pass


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


class AgentModeGateway:
    def __init__(self):
        self.calls = 0

    async def complete(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            tool_calls = [{
                "id": "edit-1",
                "type": "function",
                "function": {
                    "name": "edit_file",
                    "arguments": json.dumps({
                        "path": "main.py",
                        "old_str": "print('original')",
                        "new_str": "print('edited')",
                    }),
                },
            }]
        else:
            tool_calls = [{
                "id": "finish-1",
                "type": "function",
                "function": {
                    "name": "finish",
                    "arguments": json.dumps({"summary": "Updated the sample output"}),
                },
            }]
        return ModelResponse(
            model_used="openai/gpt-oss-20b",
            content="",
            tool_calls=tool_calls,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
            latency_ms=1,
        )


class MultiChangeAgentGateway:
    def __init__(self):
        self.calls = 0

    async def complete(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            calls = [
                {"id": "edit-1", "type": "function", "function": {"name": "edit_file", "arguments": json.dumps({"path": "main.py", "old_str": "original", "new_str": "changed"})}},
                {"id": "create-1", "type": "function", "function": {"name": "create_file", "arguments": json.dumps({"path": "helper.py", "content": "VALUE = 1\n"})}},
            ]
        else:
            calls = [{"id": "finish-1", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"summary": "Prepared two changes"})}}]
        return ModelResponse(model_used="openai/gpt-oss-20b", content="", tool_calls=calls, usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2), latency_ms=1)


class HistoryGateway:
    def __init__(self):
        self.messages = []

    async def complete(self, messages, **kwargs):
        self.messages = messages
        return ModelResponse(
            model_used="openai/gpt-oss-20b",
            content="history received",
            usage=TokenUsage(prompt_tokens=5, completion_tokens=3, total_tokens=8),
            latency_ms=1,
        )


class ConfiguredEditGateway:
    def __init__(self, changes):
        self.changes = changes
        self.calls = []

    async def complete(self, messages, **kwargs):
        self.calls.append(kwargs)
        return ModelResponse(
            model_used="openai/gpt-oss-20b",
            content="{}",
            structured_data={"summary": "Synthetic approved change", "changes": self.changes},
            usage=TokenUsage(prompt_tokens=20, completion_tokens=30, total_tokens=50),
            latency_ms=2,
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
    with TestClient(create_app(settings=Settings(), gateway=AgentModeGateway(), agent_task_db_path=tmp_path / "tasks.sqlite3")) as client:
        workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
        workspace_id = workspace.json()["workspace_id"]
        result = client.post("/api/v1/development/agent/start", json={"task_id": "agent-1", "workspace_id": workspace_id, "task": "Update output", "current_file": "main.py"})
        assert result.status_code == 200
        assert result.json()["status"] == "running"
        final = None
        for _ in range(100):
            polled = client.get("/api/v1/development/agent/agent-1")
            assert polled.status_code == 200
            if polled.json()["status"] == "pending_approval":
                final = polled.json()
                break
            time.sleep(0.01)
        assert final is not None
        assert "Editing main.py" in final["progress"]
        approved = client.post("/api/v1/development/agent/agent-1/approve", json={"paths": []})
        assert approved.status_code == 200
        assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('edited')"


def test_mantis_pending_agent_task_survives_backend_restart(tmp_path):
    (tmp_path / "main.py").write_text("print('original')", encoding="utf-8")
    task_database = tmp_path / "agent_tasks.sqlite3"

    with TestClient(
        create_app(
            settings=Settings(),
            gateway=AgentModeGateway(),
            agent_task_db_path=task_database,
        )
    ) as first:
        workspace_id = first.post(
            "/api/v1/development/workspaces/open",
            json={"workspace_path": str(tmp_path)},
        ).json()["workspace_id"]
        first.post(
            "/api/v1/development/agent/start",
            json={
                "task_id": "recover-agent",
                "workspace_id": workspace_id,
                "task": "Update output",
                "current_file": "main.py",
            },
        )
        for _ in range(100):
            state = first.get("/api/v1/development/agent/recover-agent").json()
            if state["status"] == "pending_approval":
                break
            time.sleep(0.01)
        assert state["status"] == "pending_approval"
    with TestClient(
        create_app(
            settings=Settings(),
            gateway=AgentModeGateway(),
            agent_task_db_path=task_database,
        )
    ) as restarted:
        recovered = restarted.get("/api/v1/development/agent/recover-agent")
        assert recovered.status_code == 200
        assert recovered.json()["status"] == "pending_approval"
        assert recovered.json()["changes"]["changes"][0]["path"] == "main.py"
        approved = restarted.post(
            "/api/v1/development/agent/recover-agent/approve",
            json={"paths": []},
        )
        assert approved.status_code == 200
        assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('edited')"


def test_mantis_pending_plan_survives_backend_restart(tmp_path):
    task_database = tmp_path / "agent_tasks.sqlite3"
    first = TestClient(
        create_app(
            settings=Settings(),
            gateway=AgentModeGateway(),
            agent_task_db_path=task_database,
        )
    )
    workspace_id = first.post(
        "/api/v1/development/workspaces/open",
        json={"workspace_path": str(tmp_path)},
    ).json()["workspace_id"]
    started = first.post(
        "/api/v1/development/agent/start",
        json={
            "task_id": "recover-plan",
            "workspace_id": workspace_id,
            "task": "Build a feature across multiple files",
        },
    )
    assert started.status_code == 200
    assert started.json()["status"] == "pending_plan"

    restarted = TestClient(
        create_app(
            settings=Settings(),
            gateway=AgentModeGateway(),
            agent_task_db_path=task_database,
        )
    )
    recovered = restarted.get("/api/v1/development/agent/recover-plan")
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "pending_plan"
    assert recovered.json()["plan"]


def test_mantis_agent_partial_approval_rejection_and_undo(tmp_path):
    (tmp_path / "main.py").write_text("print('original')\n", encoding="utf-8")
    with TestClient(create_app(settings=Settings(), gateway=MultiChangeAgentGateway(), agent_task_db_path=tmp_path / "tasks.sqlite3")) as client:
        workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
        started = client.post("/api/v1/development/agent/start", json={"task_id": "agent-partial", "workspace_id": workspace_id, "task": "Prepare changes"})
        assert started.status_code == 200
        for _ in range(100):
            state = client.get("/api/v1/development/agent/agent-partial").json()
            if state["status"] == "pending_approval":
                break
            time.sleep(0.01)
        assert state["status"] == "pending_approval"
        events = client.get("/api/v1/development/agent/agent-partial/events")
        assert events.status_code == 200 and "pending_approval" in events.text

        applied = client.post("/api/v1/development/agent/agent-partial/approve", json={"paths": ["main.py"], "content_by_path": {"main.py": "print('edited before apply')\n"}})
        assert applied.status_code == 200
        assert applied.json()["status"] == "pending_approval"
        assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('edited before apply')\n"
        assert not (tmp_path / "helper.py").exists()
        rejected = client.post("/api/v1/development/agent/agent-partial/reject", json={"paths": ["helper.py"]})
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "rejected"
        undone = client.post("/api/v1/development/agent/agent-partial/undo", json={})
        assert undone.status_code == 200
        assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('original')\n"
        assert not (tmp_path / "helper.py").exists()


def test_agent_history_and_undo_survive_backend_restart(tmp_path):
    (tmp_path / "main.py").write_text("print('original')", encoding="utf-8")
    task_db = tmp_path / "agent-tasks.sqlite3"
    checkpoint_db = tmp_path / "checkpoints.json"
    with TestClient(create_app(settings=Settings(), gateway=AgentModeGateway(), agent_task_db_path=task_db, checkpoint_storage_path=checkpoint_db)) as client:
        workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
        started = client.post("/api/v1/development/agent/start", json={"task_id": "persistent-agent", "conversation_id": "conversation-1", "workspace_id": workspace_id, "task": "Update output", "current_file": "main.py"})
        assert started.status_code == 200
        for _ in range(100):
            state = client.get("/api/v1/development/agent/persistent-agent").json()
            if state["status"] == "pending_approval":
                break
            time.sleep(0.01)
        assert state["status"] == "pending_approval"
        applied = client.post("/api/v1/development/agent/persistent-agent/approve", json={"paths": []})
        assert applied.json()["status"] == "applied"

    with TestClient(create_app(settings=Settings(), gateway=AgentModeGateway(), agent_task_db_path=task_db, checkpoint_storage_path=checkpoint_db)) as reopened:
        new_workspace_id = reopened.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
        history = reopened.get(f"/api/v1/development/agent/history?workspace_id={new_workspace_id}&conversation_id=conversation-1")
        assert history.status_code == 200
        assert history.json()[0]["status"] == "applied"
        assert history.json()[0]["changes"]["checkpoint_id"]
        undone = reopened.post("/api/v1/development/agent/persistent-agent/undo", json={})
        assert undone.status_code == 200
        assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('original')"

def test_mantis_edit_workflow_supports_reject_create_partial_apply_and_undo(tmp_path):
    (tmp_path / "main.py").write_text("print('original')\n", encoding="utf-8")
    gateway = ConfiguredEditGateway([
        {"path": "main.py", "change_type": "modify", "original_hash": None, "proposed_content": "print('changed')\n", "explanation": "Update output"},
        {"path": "utils.py", "change_type": "create", "original_hash": None, "proposed_content": "def helper():\n    return 1\n", "explanation": "Add helper"},
    ])
    client = TestClient(create_app(settings=Settings(), gateway=gateway, conversation_db_path=tmp_path / "history.sqlite3"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    proposal = client.post("/api/v1/development/edit/propose", json={"task_id": "multi-edit", "workspace_id": workspace_id, "task": "Update the module"})
    assert proposal.status_code == 200
    body = proposal.json()
    assert body["progress"][-1] == "Completed proposal"
    assert body["changes"][0]["additions"] == 1
    assert gateway.calls[0]["allow_fallback"] is True

    rejected = client.post("/api/v1/development/edit/multi-edit/reject", json={"paths": ["main.py"]})
    assert rejected.status_code == 200
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('original')\n"

    applied = client.post("/api/v1/development/edit/multi-edit/apply", json={"paths": ["utils.py"]})
    assert applied.status_code == 200
    assert (tmp_path / "utils.py").read_text(encoding="utf-8").startswith("def helper")
    assert applied.json()["status"] == "partial"
    undone = client.post("/api/v1/development/edit/multi-edit/undo", json={})
    assert undone.status_code == 200
    assert not (tmp_path / "utils.py").exists()
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('original')\n"
    repeated = client.post("/api/v1/development/edit/multi-edit/undo", json={})
    assert repeated.status_code == 409


def test_mantis_edit_rejects_conflicts_unsaved_buffers_and_unauthorized_paths(tmp_path):
    (tmp_path / "main.py").write_text("print('original')", encoding="utf-8")
    gateway = ConfiguredEditGateway([{"path": "main.py", "change_type": "modify", "original_hash": None, "proposed_content": "print('ai')", "explanation": "change"}])
    client = TestClient(create_app(settings=Settings(), gateway=gateway, conversation_db_path=tmp_path / "history.sqlite3"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]

    proposal = client.post("/api/v1/development/edit/propose", json={"task_id": "conflict-edit", "workspace_id": workspace_id, "task": "Change main"})
    assert proposal.status_code == 200
    (tmp_path / "main.py").write_text("print('user')", encoding="utf-8")
    conflict = client.post("/api/v1/development/edit/conflict-edit/apply", json={"paths": [], "unsaved_paths": []})
    assert conflict.status_code == 409
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "print('user')"

    proposal = client.post("/api/v1/development/edit/propose", json={"task_id": "unsaved-edit", "workspace_id": workspace_id, "task": "Change main"})
    assert proposal.status_code == 200
    blocked = client.post("/api/v1/development/edit/unsaved-edit/apply", json={"paths": [], "unsaved_paths": ["main.py"]})
    assert blocked.status_code == 409

    unsafe_gateway = ConfiguredEditGateway([{"path": "../outside.py", "change_type": "create", "original_hash": None, "proposed_content": "x", "explanation": "unsafe"}])
    unsafe_client = TestClient(create_app(settings=Settings(), gateway=unsafe_gateway, conversation_db_path=tmp_path / "unsafe.sqlite3"))
    unsafe_id = unsafe_client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    unsafe = unsafe_client.post("/api/v1/development/edit/propose", json={"task_id": "unsafe-edit", "workspace_id": unsafe_id, "task": "Escape"})
    assert unsafe.status_code == 200
    assert unsafe.json()["changes"][0]["validation_status"] == "invalid"
    assert unsafe_client.post("/api/v1/development/edit/unsafe-edit/apply", json={"paths": []}).status_code == 409


def test_mantis_conversation_history_persists_and_redacts_keys(tmp_path):
    database = tmp_path / "conversations.sqlite3"
    client = TestClient(create_app(settings=Settings(), gateway=StructuredEditGateway(), conversation_db_path=database))
    created = client.post("/api/v1/development/conversations", json={"title": "Synthetic chat"})
    assert created.status_code == 200
    conversation_id = created.json()["conversation_id"]
    appended = client.post(f"/api/v1/development/conversations/{conversation_id}/messages", json={"role": "user", "content": "token=gsk_synthetic_secret"})
    assert appended.status_code == 200
    assert appended.json()["messages"][0]["content"] == "[redacted]"
    reopened = TestClient(create_app(settings=Settings(), gateway=StructuredEditGateway(), conversation_db_path=database))
    loaded = reopened.get(f"/api/v1/development/conversations/{conversation_id}")
    assert loaded.status_code == 200
    assert loaded.json()["messages"][0]["content"] == "[redacted]"
    assert reopened.patch(f"/api/v1/development/conversations/{conversation_id}", json={"title": "Renamed"}).json()["title"] == "Renamed"
    renamed = TestClient(create_app(settings=Settings(), gateway=StructuredEditGateway(), conversation_db_path=database))
    assert renamed.get(f"/api/v1/development/conversations/{conversation_id}").json()["title"] == "Renamed"
    workspace_id = renamed.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    workspace_chat = renamed.post("/api/v1/development/conversations", json={"title": "Workspace chat", "workspace_id": workspace_id}).json()
    # The unfiltered history endpoint is the database-backed history index,
    # including conversations that were created with a workspace binding.
    assert {item["conversation_id"] for item in renamed.get("/api/v1/development/conversations").json()} == {conversation_id, workspace_chat["conversation_id"]}
    cleared = renamed.post(f"/api/v1/development/conversations/{conversation_id}/clear")
    assert cleared.status_code == 200
    assert cleared.json()["messages"] == []
    assert renamed.delete(f"/api/v1/development/conversations/{conversation_id}").status_code == 200
    restarted = TestClient(create_app(settings=Settings(), gateway=StructuredEditGateway(), conversation_db_path=database))
    assert restarted.get(f"/api/v1/development/conversations/{conversation_id}").status_code == 404
    assert [item["conversation_id"] for item in restarted.get("/api/v1/development/conversations").json()] == [workspace_chat["conversation_id"]]


def test_mantis_chat_passes_bounded_prior_messages_to_model(tmp_path):
    gateway = HistoryGateway()
    client = TestClient(create_app(settings=Settings(), gateway=gateway))
    response = client.post(
        "/api/v1/development/chat",
        json={
            "task_id": "history-chat",
            "task": "Follow up",
            "mode": "ask",
            "prior_messages": [
                {"role": "user", "content": "Earlier question"},
                {"role": "assistant", "content": "Earlier answer"},
            ],
        },
    )
    assert response.status_code == 200
    assert [message["role"] for message in gateway.messages] == ["system", "user", "assistant", "user"]
    assert gateway.messages[-3]["content"] == "Earlier question"
    assert gateway.messages[-2]["content"] == "Earlier answer"


def test_source_control_stage_commit_and_history_api(tmp_path):
    (tmp_path / "main.py").write_text("print('initial')\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Mantis Test"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "main.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "initial"], cwd=tmp_path, check=True)
    (tmp_path / "main.py").write_text("print('api-change')\n", encoding="utf-8")

    client = TestClient(create_app(settings=Settings(groq_api_key=None)))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    status = client.get(f"/api/v1/development/workspaces/{workspace_id}/git/status")
    assert status.json()["changes"][0]["path"] == "main.py"
    staged = client.post(f"/api/v1/development/workspaces/{workspace_id}/git/stage", json={"paths": ["main.py"]})
    assert staged.status_code == 200
    assert "api-change" in client.get(f"/api/v1/development/workspaces/{workspace_id}/git/diff?scope=staged").json()["diff"]
    committed = client.post(f"/api/v1/development/workspaces/{workspace_id}/git/commit", json={"message": "api change"})
    assert committed.status_code == 200
    history = client.get(f"/api/v1/development/workspaces/{workspace_id}/git/history")
    assert history.json()[0]["message"] == "api change"
