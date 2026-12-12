"""Shared PostgreSQL storage for multi-user Mantis deployments."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg import sql

from backend.core.config import DatabaseSettings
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
CREATE INDEX IF NOT EXISTS code_symbols_lookup_idx ON code_symbols(workspace_key, name, kind);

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
CREATE INDEX IF NOT EXISTS code_chunks_lookup_idx ON code_chunks(workspace_key, path);
CREATE INDEX IF NOT EXISTS code_chunks_search_idx ON code_chunks USING GIN(search_vector);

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
    def __init__(self, settings: DatabaseSettings, database_url: str | None = None):
        self.settings = settings
        if not database_url and not settings.password:
            raise ConfigurationError(
                "PostgreSQL password is missing. Set DB_PASS or MANTIS_DB_PASSWORD in .env."
            )
        self.connection_kwargs = {
            "host": settings.host,
            "port": settings.port,
            "dbname": settings.database,
            "user": settings.user,
            "password": settings.password.get_secret_value() if settings.password else None,
            "sslmode": settings.sslmode,
            "row_factory": dict_row,
        }
        self.database_url = database_url
        self.initialize()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        connection = (
            psycopg.connect(self.database_url, row_factory=dict_row)
            if self.database_url
            else psycopg.connect(**self.connection_kwargs)
        )
        try:
            connection.execute(
                sql.SQL("SET search_path TO {}, public").format(
                    sql.Identifier(self.settings.database_schema)
                )
            )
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
                sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                    sql.Identifier(self.settings.database_schema)
                )
            )
            connection.execute(SCHEMA_SQL)
