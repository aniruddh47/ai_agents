# Feature Integration

The current aniruddh architecture remained the foundation. The older agent_task_store.py implementation from origin/skDevs was intentionally not adopted because durable RunStore, supervisor, worker recovery, checkpoints, pause/resume and cancellation already exist in the target architecture.

## Integrated

- Workspace-scoped SQLite code index with file discovery, Python AST and multi-language symbol extraction, chunks, FTS search, incremental refresh, modification/deletion invalidation and status.
- Indexed search is used by agent search/context where available, with bounded WorkspaceService text search as fallback.
- Project memory is isolated by workspace, stored as approved .mantis/memory.md facts with SQLite proposal metadata.
- Memory add/update/remove proposals require explicit approval; rejection, duplicates, secrets, missing facts and workspace boundaries are handled.
- ContextService retrieves indexed chunks and approved memory without sending the whole repository.
- FastAPI APIs for index status/refresh/symbols and memory read/propose/approve/reject.
- Browser UI API wiring, indexed @symbol Quick Open, index refresh/status, and approval-gated Project Memory panel.
- Optional PostgreSQL adapters for derived index and memory data. SQLite remains default and no automatic PostgreSQL startup/migration exists.
- Explicit database configuration and optional requirements-postgresql.txt; no provider activation or live calls.

## Adapted

- The source feature design was reconciled with current FastAPI schemas, workspace authorization, ModelGateway, context limits and durable run lifecycle.
- Existing file operation routes refresh or invalidate the derived index.
- Natural-language indexed searches remove common stop words before FTS matching; fallback remains available.

## Excluded

- Entire source-branch merge/cherry-pick.
- Older competing agent task store and workflow.
- Automatic PostgreSQL installation, startup or migration.
- Cross-provider fallback and additional live providers.
- VS Code Extension implementation.
