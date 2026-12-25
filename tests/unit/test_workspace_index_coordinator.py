import asyncio

from fastapi.testclient import TestClient

from backend.services.code_index_service import CodeIndexService
from backend.services.workspace_index_coordinator import WorkspaceIndexCoordinator
from backend.services.workspace_service import WorkspaceService
from backend.core.config import Settings
from backend.main import create_app


def test_workspace_traversal_prunes_generated_directories_and_reports_limits(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    (tmp_path / "src" / "other.py").write_text("VALUE = 2\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "generated.js").write_text("bad", encoding="utf-8")
    service = WorkspaceService()
    workspace_id, _ = service.open_workspace(str(tmp_path))

    files, metadata = service.list_files_with_metadata(workspace_id, max_files=1)

    assert any(item.path.startswith("src/") and item.kind == "file" for item in files)
    assert not any("node_modules" in item.path for item in files)
    assert metadata["complete"] is False


def test_index_coordinator_deduplicates_and_cancels_background_jobs(tmp_path):
    for index in range(80):
        (tmp_path / f"module_{index}.py").write_text(f"def function_{index}():\n    return {index}\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "state" / "index.sqlite3")

    async def run():
        coordinator = WorkspaceIndexCoordinator(workspace, index, max_workers=1)
        try:
            first = coordinator.schedule(workspace_id)
            second = coordinator.schedule(workspace_id)
            assert first["job_id"] == second["job_id"]
            final = await coordinator.wait_for_quick_completion(workspace_id, timeout=10)
            assert final["status"] in {"ready", "partial"}
            assert final["job_status"] in {"completed", "partial"}
            assert final["file_count"] >= 80
        finally:
            await coordinator.shutdown()

    asyncio.run(run())


def test_live_and_ready_health_endpoints_are_lightweight(mock_gateway):
    with TestClient(create_app(settings=Settings(), gateway=mock_gateway)) as client:
        assert client.get("/health/live").json()["status"] == "ok"
        assert client.get("/health/ready").json()["status"] == "ready"
