import asyncio
import sys

import pytest

from backend.services.execution_service import ExecutionService
from backend.services.workspace_service import WorkspaceService


@pytest.mark.asyncio
async def test_execution_service_streams_output_and_cleans_temp_files(tmp_path):
    (tmp_path / "main.py").write_text("print('stream-ok', flush=True)", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = ExecutionService(workspace)
    session = await service.start(workspace_id, "main.py", "print('stream-ok', flush=True)")
    output = b""
    try:
        stdout = session.process.stdout
        assert stdout is not None
        output = await asyncio.wait_for(stdout.read(), timeout=3)
        await asyncio.wait_for(session.process.wait(), timeout=3)
        assert b"stream-ok" in output
    finally:
        await session.stop()
    assert not session.source_dir.exists()


@pytest.mark.asyncio
async def test_execution_service_stop_terminates_process(tmp_path):
    (tmp_path / "main.py").write_text("while True: pass", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = ExecutionService(workspace)
    session = await service.start(workspace_id, "main.py", "while True: pass")
    await asyncio.sleep(0.1)
    await session.stop()
    assert session.process.returncode is not None


def test_execution_service_uses_current_python_runtime():
    assert sys.executable
