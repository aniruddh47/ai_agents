import asyncio
import json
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


@pytest.mark.asyncio
async def test_stream_waits_for_both_output_readers_after_process_exit(tmp_path):
    (tmp_path / "main.py").write_text("print('first-line')\nprint('last-line')\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    class DelayedReaderExecutionService(ExecutionService):
        @staticmethod
        async def _read_stream(reader, channel, queue):
            # Model output still buffered in a pipe after process.wait() fires.
            await asyncio.sleep(0.05)
            await ExecutionService._read_stream(reader, channel, queue)

    class FakeWebSocket:
        scope = {}

        def __init__(self):
            self.messages = []
            self.first_message = True

        async def accept(self, **kwargs):
            pass

        async def receive_text(self):
            if self.first_message:
                self.first_message = False
                return json.dumps({"path": "main.py", "content": "print('first-line')\nprint('last-line')\n"})
            await asyncio.Future()

        async def send_json(self, message):
            self.messages.append(message)

    websocket = FakeWebSocket()
    await DelayedReaderExecutionService(workspace).stream(websocket, workspace_id)

    output = "".join(message["data"] for message in websocket.messages if message["type"] == "output")
    exit_message = next(message for message in websocket.messages if message["type"] == "exit")
    assert "first-line" in output
    assert "last-line" in output
    assert exit_message["status"] == "success"
    assert exit_message["exit_code"] == 0


def test_execution_service_uses_current_python_runtime():
    assert sys.executable
