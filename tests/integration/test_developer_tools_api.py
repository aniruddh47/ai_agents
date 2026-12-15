from backend.core.config import Settings
from backend.main import create_app
from tests.conftest import authorized_client


def test_workspace_tools_are_scoped_and_expose_real_runner_status(mock_gateway, tmp_path):
    root = tmp_path / "project"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_app.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (root / "app.py").write_text("from helper import answer\n", encoding="utf-8")
    (root / "helper.py").write_text("def answer(): return 1\n", encoding="utf-8")
    (root / "package.json").write_text('{"scripts":{"dev":"vite"},"devDependencies":{"vite":"6"}}', encoding="utf-8")
    app = create_app(settings=Settings(groq_api_key=None), gateway=mock_gateway,
                     usage_db_path=tmp_path / "usage.sqlite3", code_index_db_path=tmp_path / "index.sqlite3")
    client = authorized_client(app)
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(root)})
    assert opened.status_code == 200
    workspace_id = opened.json()["workspace_id"]

    tests = client.get(f"/api/v1/development/workspaces/{workspace_id}/tests")
    graph = client.get(f"/api/v1/development/workspaces/{workspace_id}/dependency-graph")
    preview = client.get(f"/api/v1/development/workspaces/{workspace_id}/preview/server")
    private_request = client.post(f"/api/v1/development/workspaces/{workspace_id}/api-playground/request", json={"method": "GET", "url": "http://127.0.0.1:8000/"})

    assert tests.status_code == 200 and tests.json()["files"][0]["cases"] == ["test_ok"]
    assert graph.status_code == 200 and {"source": "app.py", "target": "helper.py"} in graph.json()["edges"]
    assert preview.status_code == 200 and preview.json()["framework"] == "Vite"
    assert private_request.status_code == 403
    assert client.get("/api/v1/development/workspaces/other-workspace/tests").status_code == 404
