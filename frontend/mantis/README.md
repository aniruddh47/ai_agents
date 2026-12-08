# Mantis

Mantis is the desktop development workspace for the AI Agent project. Phase 1 delivers the secure M1 IDE foundation and the read-only Ask/Plan assistant modes.

## Prerequisites

- Python 3.12.x with the repository `.venv` configured.
- Node.js 20+ and npm.
- A local `.env` containing the approved Groq key when live assistant calls are required.

## Run Mantis

Use one command from `frontend/mantis`. It builds the renderer, starts FastAPI with the repository `.venv` on `127.0.0.1:8001`, waits for `/health`, and then opens the Electron desktop window:

```powershell
cd D:\ai_agents\frontend\mantis
npm.cmd run desktop
```

The desktop shell owns the backend process it starts and cleans it up when the last Mantis window closes. It uses the native Windows folder picker through the preload bridge. The production renderer always calls `http://127.0.0.1:8001`; it does not depend on a separately running Vite server.

For renderer-only development, use port `5173` and keep FastAPI on `8001`:

```powershell
cd D:\ai_agents\frontend\mantis
$env:VITE_BACKEND_URL = "http://127.0.0.1:8001"
npm.cmd run dev
```

Do not use a browser tab when testing `Open Folder`; the native picker is available in the Electron window launched by `npm.cmd run desktop`.

## Phase 1 scope

- Workspace open, file tree, file read/save, search, Monaco editing, and explicit Python/JavaScript run output.
- Ask and Plan modes routed through the A06 Development Agent and the centralized model gateway.
- Edit and Agent modes are intentionally disabled and return a planned/future status.
- The terminal accepts direct user commands in the authorized workspace; AI-initiated commands, autonomous Git mutations, frontend dashboard, LSP, debugger, and production packaging are not included.

See [../../docs/mantis/ARCHITECTURE.md](../../docs/mantis/ARCHITECTURE.md) and [../../docs/mantis/DEVELOPMENT.md](../../docs/mantis/DEVELOPMENT.md).
