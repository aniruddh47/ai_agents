import asyncio
import json

import pytest

from backend.services.lsp_service import LspError, LspService, encode_json_rpc, read_json_rpc
from backend.services.workspace_service import WorkspaceService


@pytest.mark.asyncio
async def test_json_rpc_framing_round_trip():
    reader = asyncio.StreamReader()
    message = {"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}}
    reader.feed_data(encode_json_rpc(message))
    reader.feed_eof()
    assert await read_json_rpc(reader) == message


@pytest.mark.asyncio
async def test_fake_lsp_response_is_forwarded_with_json_rpc_framing(tmp_path):
    service = WorkspaceService()
    workspace_id, root = service.open_workspace(str(tmp_path))
    lsp = LspService(service)
    reader = asyncio.StreamReader()
    reader.feed_data(encode_json_rpc({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}}))
    reader.feed_eof()

    class FakeWebSocket:
        def __init__(self):
            self.messages = []

        async def send_json(self, message):
            self.messages.append(message)

    websocket = FakeWebSocket()
    await lsp._forward_process_messages(websocket, reader, workspace_id)
    assert websocket.messages == [{"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}}]


def test_lsp_rejects_outside_workspace_and_unapproved_methods(tmp_path):
    service = WorkspaceService()
    workspace_id, root = service.open_workspace(str(tmp_path))
    lsp = LspService(service)
    inside = (root / "main.py").as_uri()
    lsp.validate_message(workspace_id, {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {"uri": inside}}})
    with pytest.raises(LspError, match="outside"):
        lsp.validate_message(workspace_id, {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {"uri": (root.parent / "outside.py").as_uri()}}})
    with pytest.raises(LspError, match="not allowed"):
        lsp.validate_message(workspace_id, {"jsonrpc": "2.0", "method": "workspace/executeCommand", "params": {}})
    with pytest.raises(LspError, match="Sensitive"):
        lsp.validate_message(workspace_id, {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {"uri": (root / ".env").as_uri()}}})


def test_lsp_status_reports_missing_server(monkeypatch):
    monkeypatch.setattr("backend.services.lsp_service.shutil.which", lambda _: None)
    status = LspService.status("python")
    assert status["available"] is False
    assert "install" in status["message"].lower()


def test_lsp_rejects_oversized_frames():
    with pytest.raises(LspError, match="size limit"):
        encode_json_rpc({"content": "x" * 4_000_001})
