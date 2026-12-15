"""HTTP playground and PostgreSQL console with bounded, workspace-scoped access."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
import uuid
from urllib.parse import urlsplit
from typing import Any

import httpx
from pydantic import SecretStr

from backend.services.workspace_service import WorkspaceError, WorkspaceService


class DeveloperToolsError(WorkspaceError):
    code = "developer_tool_error"


class ApiPlaygroundService:
    methods = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
    sensitive_response_headers = {"set-cookie", "www-authenticate", "authorization", "proxy-authenticate"}

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    async def send(self, workspace_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.workspace_service.root_for(workspace_id)
        method = str(payload.get("method", "GET")).upper()
        url = str(payload.get("url", "")).strip()
        if method not in self.methods:
            raise DeveloperToolsError("HTTP method is not supported", code="invalid_method")
        if len(url) > 4_000:
            raise DeveloperToolsError("URL exceeds the allowed length", code="invalid_url")
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise DeveloperToolsError("Enter an HTTP(S) URL without embedded credentials", code="invalid_url")
        if method in {"POST", "PUT", "PATCH", "DELETE"} and payload.get("confirmed") is not True:
            raise DeveloperToolsError("Confirm this request before sending a data-modifying HTTP method", code="confirmation_required")
        body = payload.get("body", "")
        if not isinstance(body, str) or len(body.encode("utf-8")) > 64_000:
            raise DeveloperToolsError("Request body must be text under 64 KB", code="request_too_large")
        headers = payload.get("headers", {})
        if not isinstance(headers, dict) or len(headers) > 50:
            raise DeveloperToolsError("Provide at most 50 request headers", code="invalid_headers")
        clean_headers: dict[str, str] = {}
        for key, value in headers.items():
            name, content = str(key).strip(), str(value)
            if not name or len(name) > 200 or len(content) > 8_000 or "\r" in name + content or "\n" in name + content:
                raise DeveloperToolsError("A request header is invalid or too large", code="invalid_headers")
            clean_headers[name] = content
        await self._require_public_destination(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15), follow_redirects=False, trust_env=False) as client:
                async with client.stream(method, url, headers=clean_headers, content=body if body else None) as response:
                    chunks: list[bytes] = []
                    received = 0
                    async for chunk in response.aiter_bytes():
                        remaining = 1_000_000 - received
                        if remaining <= 0:
                            break
                        chunks.append(chunk[:remaining])
                        received += min(len(chunk), remaining)
                        if len(chunk) > remaining:
                            break
                    content = b"".join(chunks)
                    result_headers = {key: value for key, value in response.headers.items()
                                      if key.casefold() not in self.sensitive_response_headers}
                    return {"status": response.status_code, "reason": response.reason_phrase,
                            "headers": result_headers, "body": content.decode("utf-8", errors="replace"),
                            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                            "truncated": received >= 1_000_000}
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise DeveloperToolsError(f"API request failed: {type(exc).__name__}", code="request_failed") from exc

    @staticmethod
    async def _require_public_destination(host: str, port: int) -> None:
        try:
            loop = asyncio.get_running_loop()
            records = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = {record[4][0] for record in records}
            if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
                raise DeveloperToolsError("Requests to local or private network destinations are blocked", code="private_destination_blocked")
        except DeveloperToolsError:
            raise
        except (OSError, ValueError) as exc:
            raise DeveloperToolsError("The destination host could not be safely resolved", code="host_unavailable") from exc


class DatabaseConsoleService:
    """Keeps entered PostgreSQL credentials in memory, scoped to the workspace."""

    max_rows = 500

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service
        self._connections: dict[tuple[str, str], dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    async def connect(self, workspace_id: str, payload: dict[str, Any]) -> dict[str, str]:
        self.workspace_service.root_for(workspace_id)
        values = {name: str(payload.get(name, "")) for name in ("host", "database", "username", "password")}
        try:
            port = int(payload.get("port", 5432))
        except (ValueError, TypeError) as exc:
            raise DeveloperToolsError("Database port must be an integer", code="invalid_database_config") from exc
        if not all(values.values()) or not 1 <= port <= 65535 or any(len(value) > 1_000 for value in values.values()):
            raise DeveloperToolsError("Provide a host, database, username, password and valid port", code="invalid_database_config")
        record = {**values, "password": SecretStr(values["password"]), "port": port, "name": str(payload.get("name") or values["database"])[:100],
                  "read_only": bool(payload.get("read_only", True))}
        try:
            await asyncio.to_thread(self._connect_and_close, record)
        except Exception as exc:
            raise DeveloperToolsError(f"PostgreSQL connection failed: {type(exc).__name__}", code="database_connection_failed") from exc
        connection_id = uuid.uuid4().hex
        async with self._lock:
            self._connections[(workspace_id, connection_id)] = record
        return {"id": connection_id, "name": record["name"], "host": record["host"], "database": record["database"],
                "read_only": record["read_only"], "status": "connected"}

    def list(self, workspace_id: str) -> list[dict[str, Any]]:
        self.workspace_service.root_for(workspace_id)
        return [{"id": key[1], "name": value["name"], "host": value["host"], "database": value["database"],
                 "read_only": value["read_only"], "status": "connected"}
                for key, value in self._connections.items() if key[0] == workspace_id]

    async def disconnect(self, workspace_id: str, connection_id: str) -> dict[str, str]:
        self.workspace_service.root_for(workspace_id)
        async with self._lock:
            self._connections.pop((workspace_id, connection_id), None)
        return {"status": "disconnected"}

    async def schema(self, workspace_id: str, connection_id: str) -> dict[str, Any]:
        return await self.query(workspace_id, connection_id,
                                "SELECT table_schema, table_name, column_name, data_type "
                                "FROM information_schema.columns "
                                "WHERE table_schema NOT IN ('pg_catalog', 'information_schema') "
                                "ORDER BY table_schema, table_name, ordinal_position LIMIT 500",
                                confirmed=False)

    async def query(self, workspace_id: str, connection_id: str, sql: str, *, confirmed: bool = False) -> dict[str, Any]:
        self.workspace_service.root_for(workspace_id)
        record = self._connections.get((workspace_id, connection_id))
        if not record:
            raise DeveloperToolsError("Database connection was not found for this workspace", code="database_connection_not_found")
        query = sql.strip()
        if not query or len(query) > 100_000 or query.count(";") > 1:
            raise DeveloperToolsError("Enter one SQL statement under 100 KB", code="invalid_query")
        first = query.lstrip().split(None, 1)[0].strip("(").upper()
        mutating = first not in {"SELECT", "SHOW", "DESCRIBE", "EXPLAIN", "WITH", "VALUES"}
        if record["read_only"] and mutating:
            raise DeveloperToolsError("This connection is read-only", code="read_only_connection")
        if mutating and not confirmed:
            raise DeveloperToolsError("Confirm before running a data-modifying statement", code="confirmation_required")
        return await asyncio.to_thread(self._execute, record, query, record["read_only"] or not confirmed)

    @staticmethod
    def _connect_and_close(record: dict[str, Any]) -> None:
        import psycopg
        with psycopg.connect(host=record["host"], port=record["port"], dbname=record["database"],
                             user=record["username"], password=record["password"].get_secret_value(), connect_timeout=5) as connection:
            connection.execute("SELECT 1")

    def _execute(self, record: dict[str, Any], query: str, readonly: bool) -> dict[str, Any]:
        import psycopg
        started = time.perf_counter()
        with psycopg.connect(host=record["host"], port=record["port"], dbname=record["database"],
                             user=record["username"], password=record["password"].get_secret_value(), connect_timeout=5,
                             options="-c statement_timeout=15000") as connection:
            if readonly:
                connection.execute("SET TRANSACTION READ ONLY")
            cursor = connection.execute(query)
            rows = cursor.fetchmany(self.max_rows) if cursor.description else []
            columns = [item.name for item in cursor.description] if cursor.description else []
            return {"columns": columns, "rows": [[self._json_value(value) for value in row] for row in rows],
                    "affected_rows": cursor.rowcount, "truncated": len(rows) >= self.max_rows,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1)}

    @staticmethod
    def _json_value(value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if hasattr(value, "isoformat"):
            return value.isoformat()
        try:
            json.dumps(value)
            return value
        except (TypeError, ValueError):
            return str(value)
