"""Optional PostgreSQL storage for Mantis deployments."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from backend.core.config import DatabaseSettings, Settings
from backend.core.exceptions import ConfigurationError


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    workspace_id TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS conversation_messages (
    message_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    model TEXT,
    usage_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    latency_ms DOUBLE PRECISION,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_proposals (
    proposal_id TEXT PRIMARY KEY,
    workspace_key TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    action TEXT NOT NULL,
    fact TEXT NOT NULL,
    reason TEXT NOT NULL,
    existing_fact TEXT,
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    resolved_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS memory_proposals_workspace_idx ON memory_proposals(workspace_key, status);

CREATE TABLE IF NOT EXISTS agent_tasks (
    task_id TEXT PRIMARY KEY,
    workspace_root TEXT NOT NULL,
    status TEXT NOT NULL,
    state_json JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS code_files (
    workspace_key TEXT NOT NULL,
    path TEXT NOT NULL,
    language TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    size_bytes BIGINT NOT NULL,
    modified_at DOUBLE PRECISION NOT NULL,
    indexed_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (workspace_key, path)
);

CREATE TABLE IF NOT EXISTS code_symbols (
    symbol_id BIGSERIAL PRIMARY KEY,
    workspace_key TEXT NOT NULL,
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    line_number INTEGER NOT NULL,
    column_number INTEGER NOT NULL,
    signature TEXT NOT NULL,
    container TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (workspace_key, path) REFERENCES code_files(workspace_key, path) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS code_chunks (
    chunk_id BIGSERIAL PRIMARY KEY,
    workspace_key TEXT NOT NULL,
    path TEXT NOT NULL,
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    content TEXT NOT NULL,
    search_vector TSVECTOR NOT NULL DEFAULT ''::tsvector,
    FOREIGN KEY (workspace_key, path) REFERENCES code_files(workspace_key, path) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS code_indexes (
    workspace_key TEXT PRIMARY KEY,
    workspace_root TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    indexed_at TIMESTAMPTZ,
    file_count INTEGER NOT NULL DEFAULT 0,
    symbol_count INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    task_id TEXT,
    workspace_root TEXT,
    restored BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoint_files (
    checkpoint_id TEXT NOT NULL REFERENCES checkpoints(checkpoint_id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    original_content TEXT,
    applied_content TEXT NOT NULL,
    original_hash TEXT,
    applied_hash TEXT NOT NULL,
    PRIMARY KEY (checkpoint_id, path)
);

CREATE TABLE IF NOT EXISTS history_records (
    version_id TEXT PRIMARY KEY,
    workspace_key TEXT NOT NULL,
    path TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS history_records_lookup_idx ON history_records(workspace_key, path, created_at DESC);

CREATE TABLE IF NOT EXISTS diagnostics (
    diagnostic_id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS diagnostics_created_idx ON diagnostics(created_at DESC);
"""


class PostgresDatabase:
    def __init__(self, settings: Settings | DatabaseSettings):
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

        if isinstance(settings, Settings):
            self.database_url = settings.database_url
            self.host = settings.database_host
            self.port = settings.database_port
            self.database = settings.database_name
            self.user = settings.database_user
            self.password = settings.database_password
            self.database_schema = settings.database_schema
        else:
            self.database_url = settings.url
            self.host = settings.host
            self.port = settings.port
            self.database = settings.database
            self.user = settings.user
            self.password = settings.password
            self.database_schema = settings.database_schema

        password = self.password.get_secret_value() if self.password else None
        if not self.database_url and not password:
            raise ConfigurationError(
                "PostgreSQL was selected but no password is configured. Set DATABASE_URL or DATABASE_PASSWORD."
            )
        self.connection_kwargs: dict[str, Any] = {
            "host": self.host,
            "port": self.port,
            "dbname": self.database,
            "user": self.user,
            "password": password,
            "row_factory": dict_row,
        }
        try:
            self.initialize()
        except Exception as exc:
            # Keep connection failures actionable while never echoing a
            # password or a full DATABASE_URL into backend/extension logs.
            detail = str(exc)
            if password:
                detail = detail.replace(password, "[redacted]")
            raise ConfigurationError(
                f"PostgreSQL connection or schema initialization failed: {detail}"
            ) from exc

    @contextmanager
    def connection(self) -> Iterator[Any]:
        connection = (
            self._psycopg.connect(self.database_url, row_factory=self._dict_row)
            if self.database_url
            else self._psycopg.connect(**self.connection_kwargs)
        )
        try:
            with connection.cursor() as cursor:
                identifier = self._psycopg.sql.Identifier(self.database_schema)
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
            connection.execute(SCHEMA_SQL)
