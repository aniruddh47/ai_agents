# Conflict and Compatibility Analysis

## Overall risk

**Overall classification: HIGH.** The committed branch graph has no independent divergence and should have low textual conflict risk, but the current working tree contains substantial newer architecture and 16 direct path overlaps. The largest risks are semantic: replacing durable worker/recovery state, enabling PostgreSQL during app construction, changing service lifecycles, and altering frontend/API contracts that are currently under active stabilization.

## Textual conflict prediction

`git merge-tree --write-tree HEAD origin/skDevs` was attempted as a non-mutating prediction. It failed because the managed filesystem denied writing an object under `.git/objects`. No index or working tree was changed by that attempt. Because `HEAD` is the merge base and `origin/skDevs` is a direct child, the committed branch-to-branch textual conflict is expected to be absent. That result must not be confused with a safe integration into the dirty worktree.

## Direct overlap with current dirty work

The 16 overlapping paths are:

1. `backend/agents/development/README.md`
2. `backend/agents/development/schemas.py`
3. `backend/api/development.py`
4. `backend/core/config.py`
5. `backend/main.py`
6. `backend/services/agent_loop.py`
7. `backend/services/agent_service.py`
8. `backend/services/agent_task_store.py`
9. `frontend/mantis/src/App.tsx`
10. `frontend/mantis/src/components/UnifiedAssistantPanel.tsx`
11. `frontend/mantis/src/services/api.ts`
12. `frontend/mantis/src/styles.css`
13. `frontend/mantis/src/types/models.ts`
14. `scripts/start-mantis.ps1`
15. `tests/integration/test_development_api.py`
16. `tests/unit/test_agent_loop.py`

These are not merely cosmetic overlaps. They touch app construction, agent state, endpoint schemas, UI state, startup/runtime behavior, and recovery tests.

## Risk matrix

| Risk | Severity | Evidence | Consequence | Required control |
|---|---|---|---|---|
| PostgreSQL becomes a startup prerequisite | CRITICAL | `configs/database.yaml` and `.env.example` enable synchronization/PostgreSQL; `PostgresDatabase` initializes during `create_app` | Backend can fail before serving health if PostgreSQL, psycopg, or password is unavailable | Keep SQLite/local default; explicit opt-in; lazy health-checked connection; startup test without PostgreSQL |
| Agent recovery regression | CRITICAL | Target adds a simpler `agent_task_store.py` and changes `AgentService` restore/persist semantics; current dirty tree has supervisor/run stores/worker | Tasks can be duplicated, lost, stuck, or restored with incompatible state | Keep current recovery graph; integrate only via an interface; restart/failure regression tests |
| API/schema contract drift | HIGH | Target modifies development schemas/routes and frontend types/API | Browser may show stale Working state or fail to parse responses | Contract tests against current API, preserve field/status compatibility |
| Provider independence regression | HIGH | Target memory extraction calls `gateway.complete`; configuration remains Groq-oriented | New feature could assume one response shape/profile or add unbounded model calls | Define structured extraction capability; use mock gateway; no provider-specific calls in services |
| Secret persistence/logging | HIGH | Memory writes model-derived facts to workspace memory; PostgreSQL adds many persistent tables | Sensitive data could be stored in memory or diagnostics | Redaction tests, deny secret patterns, never log credentials, user approval required |
| Synchronous indexing latency/failure | HIGH | Workspace open/save/create hooks refresh index | UI/API operations can become slow or fail due index errors | Background/queued indexing or bounded synchronous path with graceful degradation |
| Database schema evolution | HIGH | One large `SCHEMA_SQL` creates many tables but no migration/versioning system | Existing databases may not upgrade safely | Add schema version/migrations and backup/rollback procedure |
| Duplicate frontend implementation | MEDIUM | Assistant/App/API/styles/types all dirty and changed by target | Features may be lost or event/state logic duplicated | Manual port of minimal UI/API pieces after backend contract freeze |
| Dependency/install drift | MEDIUM | `psycopg[binary]==3.2.9` and package-lock changes | Windows environment may fail install or startup | Lock/dependency review, clean install matrix |
| Documentation divergence | LOW | Architecture/development docs changed | Operators may follow wrong startup path | Rewrite docs after final architecture decision |

## Logical conflict details

### Backend lifecycle

The target computes a database mode during app construction and replaces multiple service instances as a unit. The current dirty branch has already changed app lifecycle and runtime status/recovery. A partial port could produce mixed persistence backends—for example, PostgreSQL agent tasks with local checkpoints—or accidentally use the target's startup defaults.

### Agent task state

The target serializes only selected task state and removes a persisted record while a task is `running`; it restores non-running records and marks missing workspaces failed. The current dirty branch has dedicated worker/supervisor/run-store isolation work. These two state machines must not be combined by copying individual persistence calls without an explicit state transition contract.

### Provider boundary

The target's `MemoryService.extract` uses `gateway.complete`, which is directionally correct, but structured proposal parsing, usage/cost accounting, capability checks, retries, and cancellation must be supplied by the current `ModelGateway` abstraction. Do not move Groq/GPT-OSS details into memory or index services.

### Workspace/security boundary

The target correctly routes memory file writes through `WorkspaceService` and applies secret redaction checks, but the integration must revalidate current authorized roots, sensitive paths, workspace trust, and approval semantics. Index data should be treated as derived cache, never as authorization.

### Frontend state

The target adds memory loads after terminal task states and symbol lookup in quick-open. Current assistant/runtime-status changes may use different polling, task status, and error behavior. The UI should consume the current canonical task state and never infer completion solely from a local timer.

## Dependency and data risks

- `psycopg[binary]` must be installed in the exact Python 3.12 environment used by the launcher.
- PostgreSQL must support the SQL features used: JSONB, generated/full-text search vectors, schema-qualified search path, and `pg_trgm` is not assumed but query/index behavior should be verified.
- Existing SQLite data has no automatic migration into PostgreSQL in the inspected commit.
- PostgreSQL credentials must remain environment/secret-store supplied, never in reports, logs, React Webviews, or conversation history.

## High-risk files

`backend/main.py`, `backend/services/agent_service.py`, `backend/api/development.py`, `backend/core/config.py`, `backend/services/postgres_database.py`, `backend/services/postgres_services.py`, and the frontend assistant/API/types are the high-risk integration surface. Treat `configs/database.yaml` as a policy decision, not a mechanical file copy.

