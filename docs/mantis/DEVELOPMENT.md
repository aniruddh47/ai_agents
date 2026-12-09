# Mantis Development Guide

## Frontend workflow

Run `npm install` and then use `npm run typecheck`, `npm test`, and `npm run build` from `frontend/mantis`. Keep renderer code under `src/`, Electron-only code under `electron/`, and API calls in `src/services/api.ts`.

The supported browser launch command is `.\scripts\start-mantis.ps1` from the repository root. It verifies the repository `.venv`, starts FastAPI on `127.0.0.1:8001`, starts Vite on `127.0.0.1:5173`, waits for backend health, and opens the browser. It records and stops only the processes it owns. If a port is already occupied, the script fails safely; use `-BackendPort` and `-FrontendPort` for a separate validation session. The Electron shell remains optional and can be launched with `npm.cmd run desktop` from `frontend/mantis`.

Browser `Open Folder...` uses a typed absolute local path because a normal browser cannot read the Windows native folder picker. Configure `MANTIS_WORKSPACE_ROOTS` as a semicolon-separated allowlist in `.env` when the backend must restrict which local directories can be opened.

Use the existing Zustand store for shared UI state. Keep files and API models typed in `src/types/`. Do not add direct provider SDK calls or secrets to the frontend.

## Backend workflow

Use the existing A06 package under `backend/agents/development/`. Keep request/response models in `schemas.py`, configuration in `config.py`, prompts in `prompts.py`, and provider access through `DevelopmentAgent` and `ModelGateway`. Do not call LiteLLM or Groq directly from routes or UI code.

Workspace features must use `WorkspaceService` and preserve its path, secret, size, and encoding checks. Context additions must pass through `ContextService` so prompt size and sensitive-file rules remain centralized.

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

## Future work boundaries

Autonomous Agent Mode, AI-initiated terminal/Git operations, streaming, LSP, diagnostics, debugger integration, durable pending-task recovery after a backend restart, and autonomous LangGraph tool workflows remain out of scope. User terminal sessions and bounded Python/JavaScript Run are implemented with explicit process limits. Native folder-picker and full M4 click-through interaction are Windows desktop actions and must be manually exercised in Electron; browser-only validation is insufficient.
