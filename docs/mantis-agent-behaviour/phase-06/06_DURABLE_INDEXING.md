# Durable Indexing

The durable Agent path previously created a new `AgentLoop` without a `CodeIndexService`, causing text-search fallback. The run path now binds an index service to the isolated run workspace and refreshes it as derived cache data. Each SQLite run gets an isolated index database path, preventing process-local connection sharing and concurrent refresh collisions.

The worker reconstructs SQLite or PostgreSQL index access from persisted runtime configuration. Index refresh failures do not terminate the Agent run; bounded authorized search and symbol fallback remain available.
