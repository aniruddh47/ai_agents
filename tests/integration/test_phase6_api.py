from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.main import create_app
from tests.conftest import authorized_client

TestClient = authorized_client


def test_phase6_productivity_api(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text("# TODO: improve\nprint('ok')\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway, history_storage_path=tmp_path / "history", diagnostics_path=tmp_path / "diagnostics.log"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]

    templates = client.get("/api/v1/development/templates")
    assert templates.status_code == 200
    assert {item["id"] for item in templates.json()} >= {"python-cli", "fastapi", "react-vite", "node-script"}
    created = client.post(f"/api/v1/development/workspaces/{workspace_id}/templates/create", json={"template_id": "node-script", "target_path": "generated"})
    assert created.status_code == 200
    assert (tmp_path / "generated" / "index.js").exists()

    assert client.get(f"/api/v1/development/workspaces/{workspace_id}/todos").json()[0]["path"] == "main.py"
    assert client.get(f"/api/v1/development/workspaces/{workspace_id}/dependencies").json()[0]["manifest"] == "requirements.txt"
    recorded = client.post(f"/api/v1/development/workspaces/{workspace_id}/history", json={"path": "main.py", "content": "saved\n"})
    assert recorded.status_code == 200
    assert client.get(f"/api/v1/development/workspaces/{workspace_id}/history", params={"path": "main.py"}).json()[0]["path"] == "main.py"
    assert client.get("/api/v1/development/diagnostics").status_code == 200
