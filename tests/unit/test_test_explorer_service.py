import asyncio

import pytest

from backend.services.test_explorer_service import TestExplorerService
from backend.services.workspace_service import WorkspaceService


def test_discovery_and_dependency_graph_are_scoped_to_open_workspace(tmp_path):
    (tmp_path / "app.py").write_text("from helpers import answer\n", encoding="utf-8")
    (tmp_path / "helpers.py").write_text("def answer(): return 42\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_answer(): assert True\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = TestExplorerService(workspace)

    tests = service.discover(workspace_id)
    graph = service.dependency_graph(workspace_id)

    assert tests["framework"] == "pytest"
    assert tests["files"][0]["path"] == "tests/test_app.py"
    assert "test_answer" in tests["files"][0]["cases"]
    assert {"source": "app.py", "target": "helpers.py"} in graph["edges"]


@pytest.mark.asyncio
async def test_run_only_accepts_discovered_test_case(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_math.py").write_text("def test_sum(): assert 1 + 1 == 2\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = TestExplorerService(workspace)

    result = await service.run(workspace_id, "tests/test_math.py", "test_sum")

    assert result["status"] == "passed"
    assert result["exit_code"] == 0


@pytest.mark.asyncio
async def test_cancel_terminates_owned_test_subprocess(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_slow.py").write_text("import time\ndef test_slow(): time.sleep(30)\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = TestExplorerService(workspace)
    task = asyncio.create_task(service.run(workspace_id, "tests/test_slow.py", "test_slow", request_id="stop-test"))
    for _ in range(100):
        if "stop-test" in service._running:
            break
        await asyncio.sleep(0.02)
    assert "stop-test" in service._running
    assert await service.cancel("stop-test") is True
    result = await task
    assert result["status"] == "cancelled"
    assert "stop-test" not in service._running


def test_discovery_uses_builtin_node_runner_without_package_json(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "login.test.js").write_text("import test from 'node:test';\ntest('login form', () => {});\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    tests = TestExplorerService(workspace).discover(workspace_id)

    assert tests["framework"] == "node"
    assert tests["runner_available"] is True
