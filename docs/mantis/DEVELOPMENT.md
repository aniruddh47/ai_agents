# Mantis Development Guide

## Frontend workflow

Run `npm install` and then use `npm run typecheck`, `npm test`, and `npm run build` from `frontend/mantis`. Keep renderer code under `src/`, Electron-only code under `electron/`, and API calls in `src/services/api.ts`.

The supported desktop launch command is `npm.cmd run desktop` from `frontend/mantis`. It builds the renderer, starts the repository `.venv` FastAPI process on `127.0.0.1:8001`, waits for the development health endpoint, and opens Electron. The desktop bundle uses relative asset paths because it is loaded from `file://`. Vite development is fixed to port `5173` and proxies to backend port `8001`.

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

## Future work boundaries

Edit and Agent modes, AI-initiated terminal/Git operations, streaming, LSP, diagnostics, debugger integration, and autonomous LangGraph tool workflows remain out of scope. User terminal sessions and bounded Python/JavaScript Run are implemented with explicit process limits. Native folder-picker interaction is a Windows desktop action and must be manually exercised in Electron; browser-only validation is insufficient.
