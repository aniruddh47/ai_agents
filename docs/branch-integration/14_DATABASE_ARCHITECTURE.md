# Database Architecture

SQLite remains the default and is sufficient for the browser and Electron application without PostgreSQL, Docker or external credentials.

DATABASE_BACKEND=sqlite uses the existing local SQLite services. DATABASE_BACKEND=postgresql is opt-in and constructs lazy PostgreSQL adapters for project memory proposals and code-index derived data. Durable agent runs, conversations, history and checkpoints continue to use their existing local stores.

PostgreSQL credentials are configuration-only (DATABASE_URL or host/database/user/password fields) and are never hardcoded, logged or sent to the frontend. Schema names are validated identifiers and composed through psycopg SQL identifiers. There is no automatic server start, package installation, data migration or silent fallback when PostgreSQL is explicitly selected.

The optional dependency is isolated in requirements-postgresql.txt. Current environment validation found no psycopg installation, so PostgreSQL connectivity, schema creation and live persistence remain pending. The verified negative path is clear: explicit PostgreSQL selection fails with ConfigurationError: PostgreSQL was selected but psycopg is not installed.
