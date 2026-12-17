# Mantis Development Guide

## Frontend workflow

Run `npm install` and then use `npm run typecheck`, `npm test`, and `npm run build` from `frontend/mantis`. Keep renderer code under `src/`, Electron-only code under `electron/`, and API calls in `src/services/api.ts`.

The supported browser launch command is `.\scripts\start-mantis.ps1` from the repository root. It verifies the repository `.venv`, reads `PORT` from `.env` (8001 by default), starts Vite on `127.0.0.1:5173`, waits for backend health, and opens the browser. It records and stops only the processes it owns. If a port is already occupied, the script fails safely; use `-BackendPort` and `-FrontendPort` for a separate validation session. The Electron shell remains optional and can be launched with `npm.cmd run desktop` from `frontend/mantis`.

Browser `Open Folder...` uses a typed absolute local path because a normal browser cannot read the Windows native folder picker. Configure `MANTIS_WORKSPACE_ROOTS` as a semicolon-separated allowlist in `.env` when the backend must restrict which local directories can be opened.

Use the existing Zustand store for shared UI state. Keep files and API models typed in `src/types/`. Do not add direct provider SDK calls or secrets to the frontend.

## Backend workflow

Use the existing A06 package under `backend/agents/development/`. Keep request/response models in `schemas.py`, configuration in `config.py`, prompts in `prompts.py`, and provider access through `DevelopmentAgent` and `ModelGateway`. Do not call LiteLLM or Groq directly from routes or UI code.

Workspace features must use `WorkspaceService` and preserve its path, secret, size, and encoding checks. Context additions must pass through `ContextService` so prompt size and sensitive-file rules remain centralized.

The current backend is organized as `backend/api` (FastAPI routes), `backend/agents/development/schemas.py` (request/response entities), `backend/services` (business logic and persistence adapters), `backend/core` (shared configuration/security), and `backend/providers` (model providers). It does not yet have a separate repository package; PostgreSQL persistence adapters currently own their SQL. Keep new route logic in `api`, validation/contracts in schemas, and business behavior in services. A full repository extraction should be done feature-by-feature with service-level tests rather than mixed into configuration changes.

## Testing

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
```

For Mantis:

```powershell
cd frontend\mantis
npm run typecheck
npm test
npm run build
```

Backend tests use the mock provider and do not require a Groq key. Live calls should use synthetic, non-confidential prompts only and should never print response headers, environment values, or API keys.

## M4 edit workflow

Edit proposals run through `EditService`'s bounded LangGraph graph: validate request/workspace, call the centralized GPT-OSS 20B gateway with fallback disabled, validate every path/content/hash, calculate diff statistics, then return a pending change set. The API applies only selected pending changes after approval. `CheckpointService` records original/applied hashes and content, rolls back partial writes, detects stale files and refuses undo after unrelated edits. Ask and Plan remain read-only; Edit Mode never executes shell commands.

Use `POST /api/v1/development/edit/propose`, then `POST /api/v1/development/edit/{task_id}/apply` or `/reject`, and `/undo` after a successful application. Send `unsaved_paths` when editor buffers are dirty; the API will refuse to overwrite them.

Conversation history is available under `/api/v1/development/conversations` and is stored in the per-user Mantis application data directory (with a temporary fallback only in restricted test runners).

## Project memory workflow

The assistant reads `.mantis/memory.md` only when `@memory` is attached to a request. After a workspace response, A06 also evaluates the task, answer, and authorized context for durable project facts. Any proposed add, update, or remove remains pending in the per-user memory database until the user approves or rejects it.

Use `GET /api/v1/development/workspaces/{workspace_id}/memory` to inspect current facts and pending proposals. Create proposals with `POST .../memory/proposals`, then approve or reject them through the matching `/approve` and `/reject` endpoints. Approval changes `.mantis/memory.md`; rejection never changes the file.

The memory service rejects duplicate facts, unresolved update/remove targets, and credential-like values. It keys pending proposals by the resolved workspace path rather than the transient in-memory workspace ID, allowing proposals to remain available after a backend restart.

## Agent task recovery

`AgentTaskStore` persists approval-required Agent Mode state in the per-user Mantis application data directory. It stores the resolved workspace root, task status, plan, checklist, pending question or command, proposed change set, model metadata, and memory proposals.

When the backend starts, pending tasks are restored and their workspace roots are registered again. The UI can continue polling the same task ID. A task that was actively running when the process stopped is not resumed automatically because that could repeat tools or model calls without the user seeing the original execution. It is reported as interrupted instead.

Pending edits remain protected by the existing hash and checkpoint checks. Approval is rejected if a file changed while the backend was down, and undo remains conflict-aware.

## Code index workflow

The index is created automatically when a workspace opens. It is stored in `%LOCALAPPDATA%\Mantis\code-index.sqlite3` and keyed by the resolved workspace root, so the data survives backend restarts.

Use:

```text
GET  /api/v1/development/workspaces/{workspace_id}/index
POST /api/v1/development/workspaces/{workspace_id}/index/refresh
GET  /api/v1/development/workspaces/{workspace_id}/index/symbols?query=...
```

The normal Search API uses FTS5 for simple text queries. Advanced regex/path/glob/case-sensitive options still use the live workspace scanner. The `@symbol` Quick Open control queries the persistent symbol table. `@workspace` context includes the highest-ranked indexed chunks for the current request.

The index excludes sensitive files, symlinks, ignored paths, binary/non-UTF-8 files, and files larger than the workspace read limit. It currently extracts Python AST symbols and JavaScript/TypeScript declaration patterns; additional languages can be added without changing the storage contract.

## PostgreSQL shared-data mode

The repository configuration [configs/database.yaml](../../configs/database.yaml) enables shared PostgreSQL storage with `synchronization: true`. This mode is intended for multiple users or multiple Mantis backend instances that share one database.

Install PostgreSQL 16/17 locally, then create the application role/database:

```powershell
.\scripts\setup-postgres.ps1
```

Set the connection settings in `.env`; environment values override `configs/database.yaml`:

```text
DATABASE_SYNCHRONIZATION=true
DB_TYPE=postgres
DB_HOST=localhost
DB_NAME=auth_dbtest
DB_USER=postgres
DB_SCHEMA=mantis
DB_PASS=<your-postgres-password>
DB_PORT=5432
PORT=5000
```

`DB_PASS` may also be named `MANTIS_DB_PASSWORD` for compatibility with the PostgreSQL setup script. The application creates all required tables and indexes at startup, including conversations, memory proposals, Agent tasks, checkpoints, history, diagnostics, code files, symbols, chunks, and PostgreSQL full-text search vectors. The code index is workspace-keyed and shared across backend instances. Do not use a PostgreSQL superuser or weak/example credentials for a shared deployment; use a dedicated application role.

Mantis stores its tables in the dedicated `DB_SCHEMA` schema (default `mantis`) instead of `public`. This avoids collisions with tables belonging to other applications in the same PostgreSQL database; existing `public` tables are left untouched.

The backend can also use a complete connection string:

```text
DATABASE_URL=postgresql://mantis:<password>@127.0.0.1:5432/mantis
```

To retain the existing single-machine SQLite fallback, set:

```text
DATABASE_SYNCHRONIZATION=false
```

## Future work boundaries

Autonomous Agent Mode, AI-initiated terminal/Git operations, streaming, LSP, diagnostics, debugger integration, durable pending-task recovery after a backend restart, and autonomous LangGraph tool workflows remain out of scope. User terminal sessions and bounded Python/JavaScript Run are implemented with explicit process limits. Native folder-picker and full M4 click-through interaction are Windows desktop actions and must be manually exercised in Electron; browser-only validation is insufficient.
