import subprocess

from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.core.schemas import ModelResponse, TokenUsage
from backend.main import create_app
from tests.conftest import authorized_client

TestClient = authorized_client


class MockMantisGateway:
    async def complete(self, messages, **kwargs):
        return ModelResponse(
            model_used="openai/gpt-oss-20b",
            content="READY",
            usage=TokenUsage(prompt_tokens=3, completion_tokens=1, total_tokens=4),
            latency_ms=1,
        )


def test_workspace_editor_run_search_and_git_workflow(tmp_path):
    (tmp_path / "main.py").write_text("print('initial')\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Mantis Test"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "main.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "initial"], cwd=tmp_path, check=True)

    client = TestClient(create_app(settings=Settings(groq_api_key=None), gateway=MockMantisGateway()))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    assert opened.status_code == 200
    workspace_id = opened.json()["workspace_id"]

    created_folder = client.post(f"/api/v1/development/workspaces/{workspace_id}/folder/create", json={"path": "src"})
    created_file = client.post(f"/api/v1/development/workspaces/{workspace_id}/file/create", json={"path": "src/calc.py", "content": "print(2 + 3)\n"})
    assert created_folder.status_code == 200
    assert created_file.status_code == 200

    saved = client.post(f"/api/v1/development/workspaces/{workspace_id}/file", json={"path": "src/calc.py", "content": "print(7 * 6)\n"})
    assert saved.status_code == 200
    assert (tmp_path / "src" / "calc.py").read_text(encoding="utf-8") == "print(7 * 6)\n"

    searched = client.post(f"/api/v1/development/workspaces/{workspace_id}/search", json={"query": "7 * 6"})
    assert searched.status_code == 200
    assert searched.json()[0]["path"] == "src/calc.py"

    ran = client.post(f"/api/v1/development/workspaces/{workspace_id}/run", json={"path": "src/calc.py", "content": "print(7 * 6)\n"})
    assert ran.status_code == 200
    assert ran.json()["status"] == "success"
    assert "42" in ran.json()["output"]

    renamed = client.post(f"/api/v1/development/workspaces/{workspace_id}/rename", json={"source": "src/calc.py", "destination": "src/math.py"})
    assert renamed.status_code == 200
    assert (tmp_path / "src" / "math.py").exists()

    status = client.get(f"/api/v1/development/workspaces/{workspace_id}/git/status")
    history = client.get(f"/api/v1/development/workspaces/{workspace_id}/git/history")
    assert status.status_code == 200
    assert status.json()["branch"] in {"master", "main"}
    assert history.status_code == 200
    assert history.json()[0]["message"] == "initial"

    staged = client.post(f"/api/v1/development/workspaces/{workspace_id}/git/stage", json={"paths": ["src/math.py"]})
    unstaged = client.post(f"/api/v1/development/workspaces/{workspace_id}/git/unstage", json={"paths": ["src/math.py"]})
    assert staged.status_code == 200
    assert unstaged.status_code == 200

    deleted = client.post(f"/api/v1/development/workspaces/{workspace_id}/delete", json={"path": "src/math.py"})
    assert deleted.status_code == 200
    assert not (tmp_path / "src" / "math.py").exists()


def test_chat_works_without_open_workspace():
    client = TestClient(create_app(settings=Settings(groq_api_key=None), gateway=MockMantisGateway()))
    response = client.post("/api/v1/development/chat", json={"task_id": "no-workspace", "task": "Hi", "mode": "ask"})
    assert response.status_code == 200
    assert response.json()["model_used"] == "claude-sonnet-5-5"
    assert response.json()["answer"] == "Hi! How can I help you today?"


def test_chat_greeting_responses_are_context_appropriate():
    client = TestClient(create_app(settings=Settings(groq_api_key=None), gateway=MockMantisGateway()))
    thanks = client.post("/api/v1/development/chat", json={"task_id": "thanks", "task": "thanks bhai", "mode": "ask"})
    good = client.post("/api/v1/development/chat", json={"task_id": "good", "task": "good", "mode": "ask"})
    assert thanks.json()["answer"].startswith("You’re welcome!")
    assert good.json()["answer"].startswith("Great!")
