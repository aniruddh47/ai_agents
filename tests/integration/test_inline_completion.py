import json

from backend.core.config import Settings
from backend.main import create_app
from tests.conftest import authorized_client


def test_inline_completion_uses_configured_gateway_and_workspace_context(mock_gateway, tmp_path):
    (tmp_path / "app.py").write_text("def calculate(value):\n    ", encoding="utf-8")
    mock_gateway.provider.response_text = "return value * 2"
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    response = client.post("/api/v1/development/inline-completion", json={
        "workspace_id": workspace_id,
        "path": "app.py",
        "prefix": "def calculate(value):\n    ",
        "suffix": "",
        "language": "python",
    })

    assert response.status_code == 200
    assert response.json() == {"text": "return value * 2"}
    assert mock_gateway.provider.calls[-1].messages[0]["role"] == "system"


def test_inline_completion_rejects_paths_outside_the_workspace(mock_gateway, tmp_path):
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    response = client.post("/api/v1/development/inline-completion", json={
        "workspace_id": workspace_id,
        "path": "../outside.py",
        "prefix": "print(",
        "suffix": ")",
        "language": "python",
    })

    assert response.status_code == 403
    assert mock_gateway.provider.calls == []


def test_project_search_returns_absolute_line_numbers_and_filters(mock_gateway, tmp_path):
    lines = [f"value_{number} = {number}" for number in range(1, 101)]
    lines[94] = "authentication_handler = True"
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "auth.py").write_text("\n".join(lines), encoding="utf-8")
    (tmp_path / "other.py").write_text("authentication_handler = False", encoding="utf-8")
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    response = client.get(f"/api/v1/development/workspaces/{workspace_id}/analysis/search", params={
        "query": "authentication handler", "folder": "src", "extension": "py",
    })

    assert response.status_code == 200
    matches = response.json()["matches"]
    assert matches
    assert all(item["path"].startswith("src/") for item in matches)
    assert any(item["line"] == 95 for item in matches)


def test_project_impact_analysis_separates_confirmed_references_from_inferred_tests(mock_gateway, tmp_path):
    (tmp_path / "service.py").write_text("def authenticate_user(user):\n    return user\n", encoding="utf-8")
    (tmp_path / "test_service.py").write_text("from service import authenticate_user\n\ndef test_authenticate_user():\n    authenticate_user(None)\n", encoding="utf-8")
    (tmp_path / "adapter.py").write_text("from service import authenticate_user\n", encoding="utf-8")
    (tmp_path / "router.py").write_text("from adapter import authenticate_user\n", encoding="utf-8")
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    response = client.get(f"/api/v1/development/workspaces/{workspace_id}/analysis/impact", params={"query": "authenticate_user"})

    assert response.status_code == 200
    result = response.json()
    assert any(item["path"] == "service.py" for item in result["definitions"])
    assert any(item["path"] == "test_service.py" and item["certainty"] == "confirmed_text_reference" for item in result["direct_references"])
    assert any(item["path"] == "test_service.py" and item["certainty"] == "inferred_test_by_name" for item in result["potential_tests"])
    assert any(item["path"] == "adapter.py" and item["certainty"] == "inferred_import_reference" for item in result["import_dependents"])
    assert any(item["path"] == "router.py" and item["certainty"] == "inferred_transitive_import_reference" for item in result["inferred_relationships"])


def test_code_review_returns_only_cited_workspace_locations_and_is_read_only(mock_gateway, tmp_path):
    source = "def unsafe(value):\n    return eval(value)\n"
    (tmp_path / "app.py").write_text(source, encoding="utf-8")
    mock_gateway.provider.scripted_responses = [{"content": '{"findings":[{"title":"Dynamic evaluation","severity":"high","confidence":"confirmed","path":"app.py","line":2,"evidence":"eval(value)","why_it_matters":"Untrusted input can execute code.","suggested_fix":"Use a safe parser."},{"title":"Invented","severity":"high","confidence":"confirmed","path":"outside.py","line":1,"evidence":"x","why_it_matters":"x","suggested_fix":"x"}]}'}]
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    response = client.post(f"/api/v1/development/workspaces/{workspace_id}/analysis/review/ai", json={
        "query": "Review this function", "path": "app.py", "selection": "def unsafe(value):\n    return eval(value)",
    })

    assert response.status_code == 200
    result = response.json()
    assert len(result["findings"]) == 1
    assert result["findings"][0]["path"] == "app.py"
    assert result["findings"][0]["line"] == 2
    assert result["read_only"] is True
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == source


def test_code_review_uses_attached_file_context_without_extra_prompt(mock_gateway, tmp_path):
    source = "def unsafe(value):\n    return eval(value)\n"
    (tmp_path / "app.py").write_text(source, encoding="utf-8")
    mock_gateway.provider.scripted_responses = [{"content": '{"findings":[{"title":"Dynamic evaluation","severity":"high","confidence":"confirmed","path":"app.py","line":2,"evidence":"eval(value)","why_it_matters":"Untrusted input can execute code.","suggested_fix":"Use a safe parser."}]}'}]
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    response = client.post(f"/api/v1/development/workspaces/{workspace_id}/analysis/review/ai", json={
        "context_refs": ["@file:app.py"],
    })

    assert response.status_code == 200
    assert response.json()["findings"][0]["path"] == "app.py"
    assert "return eval(value)" in mock_gateway.provider.calls[-1].messages[-1]["content"]


def test_test_draft_uses_only_active_file_and_small_test_setup_context(mock_gateway, tmp_path):
    (tmp_path / ".mantis").mkdir()
    (tmp_path / ".mantis" / "launch.json").write_text('{"version":"0.2.0","configurations":[]}', encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\nasyncio_mode = auto\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_config.py").write_text("def test_example():\n    assert True\n", encoding="utf-8")
    mock_gateway.provider.scripted_responses = [{"content": json.dumps({
        "framework": "pytest",
        "rationale": "Validate the launch configuration fields.",
        "test_content": 'import json\n\ndef test_launch_config_has_version(tmp_path):\n    path = tmp_path / "launch.json"\n    path.write_text(\'{"version": "0.2.0", "configurations": []}\')\n    data = json.loads(path.read_text())\n    assert data["version"] == "0.2.0"',
    })}]
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    response = client.post(f"/api/v1/development/workspaces/{workspace_id}/tests/draft", json={
        "path": ".mantis/launch.json", "context_refs": ["@file:.mantis/launch.json"],
    })

    assert response.status_code == 200
    result = response.json()
    assert result["framework"] == "pytest"
    assert result["test_path"] == "tests/test_launch.py"
    assert result["draft_only"] is True
    assert "pytest.ini" in result["sources"]
    assert "launch.json" in mock_gateway.provider.calls[-1].messages[-1]["content"]


def test_architecture_inventory_and_duplicate_action_are_workspace_scoped(mock_gateway, tmp_path):
    repeated = "def normalize(value):\n    value = value.strip()\n    value = value.lower()\n    value = value.replace('-', '_')\n    return value\n"
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "one.py").write_text(repeated, encoding="utf-8")
    (tmp_path / "src" / "two.py").write_text(repeated, encoding="utf-8")
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    architecture = client.get(f"/api/v1/development/workspaces/{workspace_id}/analysis/architecture")
    duplicates = client.get(f"/api/v1/development/workspaces/{workspace_id}/analysis/duplicates")

    assert architecture.status_code == 200
    assert architecture.json()["index"]["status"] == "ready"
    assert "src/one.py" in architecture.json()["repository_map"]
    assert duplicates.status_code == 200
    assert duplicates.json()["duplicate_blocks"]
    assert {item["path"] for item in duplicates.json()["duplicate_blocks"][0]["locations"]} == {"src/one.py", "src/two.py"}


def test_debug_analysis_uses_terminal_output_and_does_not_claim_verification(mock_gateway, tmp_path):
    (tmp_path / "app.py").write_text("def load():\n    return missing_name\n", encoding="utf-8")
    mock_gateway.provider.scripted_responses = [{"content": '{"root_cause":"Undefined name","confidence":"high","affected":[{"path":"app.py","line":2,"explanation":"The name is not defined."}],"suggested_fix":"Define the value before use.","validation_steps":["Run the project tests"]}'}]
    client = authorized_client(create_app(settings=Settings(), gateway=mock_gateway))
    opened = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)})
    workspace_id = opened.json()["workspace_id"]

    response = client.post(f"/api/v1/development/workspaces/{workspace_id}/analysis/debug/ai", json={
        "query": "NameError: missing_name", "path": "app.py", "terminal_output": "NameError: missing_name",
    })

    assert response.status_code == 200
    result = response.json()
    assert result["verified"] is False
    assert result["affected"][0]["line"] == 2
    assert "NameError: missing_name" in mock_gateway.provider.calls[-1].messages[-1]["content"]
