"""Secure, workspace-scoped JSON-RPC bridge for local language servers."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from fastapi import WebSocket, WebSocketDisconnect

from backend.services.workspace_service import WorkspaceError, WorkspaceService

logger = logging.getLogger(__name__)
MAX_MESSAGE_BYTES = 4_000_000


class LspError(RuntimeError):
    """A client-safe language-server error."""

    def __init__(self, message: str, *, code: str = "lsp_error") -> None:
        super().__init__(message)
        self.code = code


def encode_json_rpc(message: dict[str, Any]) -> bytes:
    payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_MESSAGE_BYTES:
        raise LspError("Language-server message exceeds the configured size limit", code="message_too_large")
    return b"Content-Length: " + str(len(payload)).encode("ascii") + b"\r\n\r\n" + payload


async def read_json_rpc(reader: asyncio.StreamReader) -> dict[str, Any] | None:
    """Read one LSP Content-Length frame from a subprocess stdout stream."""
    try:
        headers = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        return None
    content_length = None
    for line in headers.decode("ascii", errors="replace").splitlines():
        if line.lower().startswith("content-length:"):
            content_length = int(line.split(":", 1)[1].strip())
            break
    if content_length is None or content_length < 0 or content_length > MAX_MESSAGE_BYTES:
        raise LspError("Language server returned an invalid message length", code="invalid_lsp_frame")
    try:
        raw = await reader.readexactly(content_length)
        message = json.loads(raw.decode("utf-8"))
    except (asyncio.IncompleteReadError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LspError("Language server returned invalid JSON", code="invalid_lsp_message") from exc
    if not isinstance(message, dict):
        raise LspError("Language-server messages must be JSON objects", code="invalid_lsp_message")
    return message


class LspService:
    """Manages allowlisted local LSP processes and validates every workspace URI."""

    _commands = {
        "python": (("pyright-langserver", "--stdio"), ("pylsp",)),
        "javascript": (("typescript-language-server", "--stdio"),),
        "typescript": (("typescript-language-server", "--stdio"),),
        "json": (("vscode-json-languageserver", "--stdio"),),
        "css": (("vscode-css-language-server", "--stdio"),),
        "html": (("vscode-html-language-server", "--stdio"),),
    }
    _allowed_methods = {
        "initialize", "initialized", "shutdown", "exit",
        "textDocument/didOpen", "textDocument/didChange", "textDocument/didClose",
        "textDocument/completion", "completionItem/resolve", "textDocument/hover",
        "textDocument/signatureHelp", "textDocument/definition", "textDocument/declaration",
        "textDocument/implementation", "textDocument/typeDefinition", "textDocument/references",
        "textDocument/rename", "textDocument/documentSymbol", "workspace/symbol",
        "textDocument/formatting", "textDocument/rangeFormatting", "textDocument/codeAction",
        "workspace/didChangeConfiguration", "workspace/didChangeWorkspaceFolders",
    }

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    @classmethod
    def _language(cls, language: str) -> str:
        normalized = language.lower().lstrip(".")
        aliases = {"py": "python", "js": "javascript", "ts": "typescript", "tsx": "typescript", "jsx": "javascript"}
        return aliases.get(normalized, normalized)

    @classmethod
    def command_for(cls, language: str) -> tuple[str, ...] | None:
        for command in cls._commands.get(cls._language(language), ()):
            if shutil.which(command[0]):
                return command
        return None

    @classmethod
    def status(cls, language: str) -> dict[str, Any]:
        normalized = cls._language(language)
        configured = cls._commands.get(normalized, ())
        command = cls.command_for(normalized)
        return {
            "language": normalized,
            "available": command is not None,
            "command": command[0] if command else (configured[0][0] if configured else None),
            "message": None if command else f"No language server is installed for {normalized}. Install pyright-langserver or the configured language server.",
        }

    @staticmethod
    def _path_from_uri(uri: str) -> Path:
        parsed = urlparse(uri)
        if parsed.scheme != "file":
            raise LspError("Only file:// language-server URIs are allowed", code="invalid_lsp_path")
        return Path(url2pathname(unquote(parsed.path)))

    def _validate_uri(self, workspace_id: str, uri: str) -> None:
        path = self._path_from_uri(uri)
        if self.workspace_service._is_sensitive(path):
            raise LspError("Sensitive files are not available to the language server", code="sensitive_file")
        root = self.workspace_service.root_for(workspace_id)
        try:
            relative = path.resolve(strict=False).relative_to(root)
        except ValueError as exc:
            raise LspError("Language-server path is outside the authorized workspace", code="path_escape") from exc
        self.workspace_service.safe_path(workspace_id, relative.as_posix())

    def validate_message(self, workspace_id: str, message: dict[str, Any]) -> None:
        method = message.get("method")
        if method is not None and method not in self._allowed_methods:
            raise LspError(f"Language-server method is not allowed: {method}", code="method_not_allowed")

        def walk(value: Any, key: str = "") -> None:
            if isinstance(value, dict):
                for child_key, child_value in value.items():
                    if child_key == "uri" and isinstance(child_value, str):
                        self._validate_uri(workspace_id, child_value)
                    walk(child_value, child_key)
            elif isinstance(value, list):
                for child in value:
                    walk(child, key)

        walk(message)

    @staticmethod
    def _environment() -> dict[str, str]:
        blocked = {"GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
        return {key: value for key, value in os.environ.items() if key.upper() not in blocked}

    async def bridge(self, websocket: WebSocket, workspace_id: str, language: str) -> None:
        root = self.workspace_service.root_for(workspace_id)
        await websocket.accept(subprotocol=websocket.scope.get("mantis.auth_subprotocol"))
        command = self.command_for(language)
        if command is None:
            await websocket.send_json({"type": "lsp_status", "available": False, **self.status(language)})
            await websocket.close(code=1011, reason="Language server is not installed")
            return

        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(root),
                env=self._environment(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (OSError, ValueError) as exc:
            logger.exception("Unable to start language server %s for workspace %s", command[0], workspace_id)
            await websocket.send_json({"type": "lsp_status", "available": False, "message": f"Could not start {command[0]}: {exc}"})
            await websocket.close(code=1011, reason="Language server failed to start")
            return

        reader_task = asyncio.create_task(self._forward_process_messages(websocket, process.stdout, workspace_id))
        stderr_task = asyncio.create_task(self._drain_stderr(process.stderr, command[0]))
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    message = json.loads(raw)
                    if not isinstance(message, dict):
                        raise ValueError("message must be an object")
                    self.validate_message(workspace_id, message)
                    frame = encode_json_rpc(message)
                except (json.JSONDecodeError, ValueError, LspError) as exc:
                    await websocket.send_json({"type": "lsp_error", "code": getattr(exc, "code", "invalid_message"), "message": str(exc)})
                    continue
                if process.stdin is None:
                    break
                process.stdin.write(frame)
                await process.stdin.drain()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            reader_task.cancel()
            stderr_task.cancel()
            await asyncio.gather(reader_task, stderr_task, return_exceptions=True)
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=2)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()

    async def _forward_process_messages(self, websocket: WebSocket, stdout: asyncio.StreamReader | None, workspace_id: str) -> None:
        if stdout is None:
            return
        try:
            while True:
                message = await read_json_rpc(stdout)
                if message is None:
                    return
                self._validate_server_uris(workspace_id, message)
                await websocket.send_json(message)
        except (LspError, WebSocketDisconnect, RuntimeError) as exc:
            if isinstance(exc, LspError):
                logger.warning("Blocked unsafe language-server response: %s", exc)
            return

    def _validate_server_uris(self, workspace_id: str, message: dict[str, Any]) -> None:
        def walk(value: Any) -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    if key == "uri" and isinstance(child, str):
                        self._validate_uri(workspace_id, child)
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(message)

    @staticmethod
    async def _drain_stderr(stderr: asyncio.StreamReader | None, command: str) -> None:
        if stderr is None:
            return
        while True:
            line = await stderr.readline()
            if not line:
                return
            logger.warning("%s: %s", command, line.decode("utf-8", errors="replace").rstrip())
