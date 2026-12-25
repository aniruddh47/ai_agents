# Shahrukh Feature Discovery

## Source and confidence

The available source ref is `origin/skDevs` at `5e5a5d0`; `origin/shahrukh` was not available. The feature list below comes from the actual Git objects, not only the commit subject. No source branch was checked out.

## Feature inventory

### 1. PostgreSQL-backed persistence topology

**Purpose:** Move conversations, memory proposals, agent tasks, code index data, checkpoints, history, and diagnostics into PostgreSQL when configured.

**Related files:** `backend/services/postgres_database.py`, `backend/services/postgres_services.py`, `backend/main.py`, `backend/core/config.py`, `configs/database.yaml`, `requirements.txt`, `scripts/setup-postgres.ps1`.

**Implementation:** A `PostgresDatabase` initializes a schema and tables. Seven PostgreSQL service classes implement persistence-specific operations. `create_app` chooses PostgreSQL services when `database_synchronization` and `backend == postgresql` are true; otherwise it constructs the existing local services.

**Completeness:** Broadly implemented in the commit, with unit/config/integration changes, but not validated against a live database in this task. It is operationally incomplete for an installation without PostgreSQL, credentials, migration policy, backup policy, or a tested connection lifecycle.

**Compatibility:** Potentially incompatible with the current uncommitted backend recovery and local persistence changes. The target defaults PostgreSQL on, while the current project historically starts with local services. This is a critical startup/regression risk.

**Decision:** `REQUIRES FURTHER REVIEW`; extract interfaces and make opt-in only.

### 2. Persistent incremental code index

**Purpose:** Improve workspace search, symbol lookup, and context retrieval.

**Related files:** `backend/services/code_index_service.py`, `backend/services/postgres_services.py`, `backend/services/context_service.py`, `backend/services/agent_loop.py`, API schemas/routes, frontend App/API/types, and tests.

**Implementation:** Local `CodeIndexService` uses SQLite tables and FTS5, stores file hashes/chunks, parses Python AST symbols, supports full/incremental refresh, symbols, search, and context chunks. The PostgreSQL subclass uses PostgreSQL full-text search. Workspace open/save/create/rename/delete hooks refresh or remove indexed paths.

**Completeness:** Substantial and test-backed at unit level in the source branch. It has not been tested here against the current dirty provider/recovery code or large/hostile workspaces.

**Compatibility:** Conceptually useful and provider-independent, but it must use current workspace authorization and recovery-safe lifecycle hooks. Calling refresh synchronously during workspace open/save could add latency or failure modes.

**Decision:** `ADAPT TO CURRENT ARCHITECTURE`; retain local SQLite default and add contract tests before optional PostgreSQL support.

### 3. Project memory and proposal workflow

**Purpose:** Persist approved project facts and let the model propose additions/updates/removals for explicit user approval.

**Related files:** `backend/services/memory_service.py`, `backend/services/postgres_services.py`, `backend/api/development.py`, `backend/agents/development/schemas.py`, `backend/services/agent_service.py`, frontend assistant/API/types/styles, and `tests/unit/test_memory_service.py`.

**Implementation:** Facts are written to `.mantis/memory.md`; proposal status is stored locally or in PostgreSQL. Secret-bearing facts/reasons are rejected/redacted. The gateway can extract proposals from an answer; user routes approve/reject proposals.

**Completeness:** The workflow is represented end-to-end in the target source and tests, but model-assisted extraction and secret handling need current mock-provider tests. The target call path can add an extra model completion after agent work.

**Compatibility:** Compatible in principle with ModelGateway, but the current multi-provider architecture must define a structured extraction contract and cost/timeout behavior. Memory files are user workspace state and must not be written without approval.

**Decision:** `ADAPT TO CURRENT ARCHITECTURE`.

### 4. Agent task persistence and restore

**Purpose:** Keep non-running task states available across backend restarts and restore them with workspace roots.

**Related files:** `backend/services/agent_task_store.py`, `backend/services/agent_service.py`, schemas, tests, and PostgreSQL task store.

**Implementation:** The target serializes task state to SQLite/PostgreSQL, restores change sets/commands/memory proposals, and marks unavailable workspaces failed. It persists state at approval, cancellation, failure, and terminal transitions.

**Completeness:** Present in target code. The target version is an older/simpler task-store approach than the current dirty `agent_supervisor`, `run_store`, `run_workspace`, worker, and phase recovery work.

**Compatibility:** High conflict probability. Copying it would risk reintroducing the previously observed stuck Working/restart synchronization behavior or bypassing the current durable run state model.

**Decision:** `ALREADY IMPLEMENTED` for the current recovery direction; compare behavior only and do not copy the file.

### 5. Frontend index and memory experience

**Purpose:** Show index status, search symbols in quick-open, display project memory, and approve/reject proposals.

**Related files:** `frontend/mantis/src/App.tsx`, `UnifiedAssistantPanel.tsx`, `services/api.ts`, `types/models.ts`, `styles.css`, tests.

**Implementation:** API methods call index and memory routes. Quick-open can load symbols. Assistant UI loads memory and exposes proposal actions and forget proposals.

**Completeness:** UI/API wiring is present, with modified component tests. No current build/test result was produced in this comparison.

**Compatibility:** Direct replacement is unsafe because all major frontend files are dirty on `aniruddh`, including assistant and runtime status work.

**Decision:** `MANUALLY INTEGRATE` after backend contracts stabilize.

### 6. PostgreSQL setup and startup changes

**Purpose:** Provision a local PostgreSQL role/database and derive the backend port from application settings.

**Related files:** `scripts/setup-postgres.ps1`, `scripts/start-mantis.ps1`, `.env.example`, docs.

**Implementation:** The setup script prompts for secure strings, invokes `psql`, sets/removes `PGPASSWORD`, and prints the environment variable name needed. The start script resolves port from `get_settings()` when no explicit port is supplied.

**Compatibility:** Startup changes overlap current scripts and recent backend availability fixes. Database setup should not become a prerequisite for normal local startup.

**Decision:** `MANUALLY INTEGRATE` only as optional tooling; exclude PostgreSQL-enabling defaults.

## API surface discovered

The target adds:

- `GET /api/v1/development/workspaces/{workspace_id}/memory`
- `POST /api/v1/development/workspaces/{workspace_id}/memory/proposals`
- `POST /api/v1/development/workspaces/{workspace_id}/memory/proposals/{proposal_id}/approve`
- `POST /api/v1/development/workspaces/{workspace_id}/memory/proposals/{proposal_id}/reject`
- `GET /api/v1/development/workspaces/{workspace_id}/index`
- `POST /api/v1/development/workspaces/{workspace_id}/index/refresh`
- `GET /api/v1/development/workspaces/{workspace_id}/index/symbols`

It also changes workspace file mutation/open hooks and agent response metadata. These are API-compatible additions only if the current dirty schemas/routes preserve existing fields and status semantics.

## Classification summary

| Classification | Features |
|---|---|
| Completely new | Code index, memory proposal workflow, PostgreSQL persistence topology, PostgreSQL setup helper |
| Improvement to existing | Context search, agent search, task persistence, frontend assistant/quick-open |
| Duplicate/overlapping current work | Agent task store, startup port handling, assistant/API/types changes |
| Potentially incompatible | PostgreSQL enabled defaults, service graph replacement, task restore semantics |
| UI-only/mostly UI | Memory panel, index status/symbol quick-open styling |

