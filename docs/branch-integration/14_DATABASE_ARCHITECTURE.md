# Database Architecture

SQLite remains the default and is sufficient for the browser and Electron application without PostgreSQL, Docker or external credentials.

DATABASE_BACKEND=sqlite uses the existing local SQLite services. DATABASE_BACKEND=postgresql constructs PostgreSQL adapters for conversations, history, diagnostics, memory proposals, and code-index derived data; agent runs, edit proposals, and checkpoints retain their existing local stores. Set MANTIS_REQUIRE_POSTGRES=true for a deployment that must fail startup rather than silently selecting SQLite.

PostgreSQL credentials are configuration-only (DATABASE_URL or host/database/user/password fields) and are never hardcoded, logged or sent to the frontend. Schema names are validated identifiers and composed through psycopg SQL identifiers. There is no automatic server start, package installation, data migration or silent fallback when PostgreSQL is explicitly selected.

The dependency is isolated in requirements-postgresql.txt. PostgreSQL startup validates connectivity and initializes the configured schema. Conversation records are not automatically migrated from existing SQLite files; they remain in SQLite until an explicit migration is performed.
