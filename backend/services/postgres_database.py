"""Optional PostgreSQL connection/schema for project memory and code index.

The durable agent RunStore, conversations, history and checkpoints remain on
their existing SQLite/local implementations. PostgreSQL is opt-in and never
constructed in the default SQLite mode.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from backend.core.config import Settings
from backend.core.exceptions import ConfigurationError


class PostgresDatabase:
    def __init__(self, settings: Settings):
        self.settings = settings
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise ConfigurationError(
                "PostgreSQL was selected but psycopg is not installed. Install requirements-postgresql.txt."
            ) from exc
        self._psycopg = psycopg
        self._dict_row = dict_row
        password = settings.database_password.get_secret_value() if settings.database_password else None
        if not settings.database_url and not password:
            raise ConfigurationError(
                "PostgreSQL was selected but no password is configured. Set DATABASE_URL or DATABASE_PASSWORD."
            )
        self.connection_kwargs: dict[str, Any] = {
            "host": settings.database_host,
            "port": settings.database_port,
            "dbname": settings.database_name,
            "user": settings.database_user,
            "password": password,
            "row_factory": dict_row,
        }
        self.initialize()

    @contextmanager
    def connection(self) -> Iterator[Any]:
        connection = self._psycopg.connect(self.settings.database_url, row_factory=self._dict_row) if self.settings.database_url else self._psycopg.connect(**self.connection_kwargs)
        try:
            with connection.cursor() as cursor:
                identifier = self._psycopg.sql.Identifier(self.settings.database_schema)
                cursor.execute(self._psycopg.sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(identifier))
                cursor.execute(self._psycopg.sql.SQL("SET search_path TO {}, public").format(identifier))
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS project_memory_proposals (
                    proposal_id TEXT PRIMARY KEY, workspace_key TEXT NOT NULL,
                    action TEXT NOT NULL, fact TEXT NOT NULL, reason TEXT NOT NULL,
                    existing_fact TEXT, status TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL, resolved_at TIMESTAMPTZ
                );
                CREATE INDEX IF NOT EXISTS project_memory_workspace_idx
                    ON project_memory_proposals(workspace_key, status);
                CREATE TABLE IF NOT EXISTS code_index_workspaces (
                    workspace_key TEXT PRIMARY KEY, workspace_root TEXT NOT NULL,
                    status TEXT NOT NULL, error TEXT, indexed_at TIMESTAMPTZ,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    symbol_count INTEGER NOT NULL DEFAULT 0,
                    chunk_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS code_index_files (
                    workspace_key TEXT NOT NULL, path TEXT NOT NULL,
                    language TEXT NOT NULL, content_hash TEXT NOT NULL,
                    size_bytes BIGINT NOT NULL, indexed_at TIMESTAMPTZ NOT NULL,
                    PRIMARY KEY (workspace_key, path)
                );
                CREATE TABLE IF NOT EXISTS code_index_symbols (
                    workspace_key TEXT NOT NULL, path TEXT NOT NULL,
                    name TEXT NOT NULL, kind TEXT NOT NULL, line_number INTEGER NOT NULL,
                    column_number INTEGER NOT NULL, signature TEXT NOT NULL, container TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS code_index_chunks (
                    workspace_key TEXT NOT NULL, path TEXT NOT NULL,
                    line_start INTEGER NOT NULL, line_end INTEGER NOT NULL,
                    content_hash TEXT NOT NULL, content TEXT NOT NULL
                );
                """
            )
