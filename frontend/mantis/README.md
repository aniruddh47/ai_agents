# AI Agent

AI Agent is the desktop development workspace for the AI Agent project. M4 adds approval-based GPT-OSS code editing, real Monaco diffs, hash-aware checkpoints, conflict detection, undo and local conversation persistence while retaining the secure Ask/Plan foundation.

## Prerequisites

- Python 3.12.x with the repository `.venv` configured.
- Node.js 20+ and npm.
- A local `.env` containing the approved Groq key when live assistant calls are required.

## Run AI Agent

For the browser frontend, start the GitHub API and Vite in separate terminals. From the repository root, start FastAPI:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --port 8000
```

Then from `frontend/mantis`, start Vite:

```powershell
 npm.cmd run dev
```

Open `http://127.0.0.1:5173/`. Vite proxies `/api` to `http://127.0.0.1:8000`.
The backend serves the Mantis workspace, Git source control, and GitHub integration
APIs used by the frontend.

To enable GitHub OAuth, set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`,
`GITHUB_CALLBACK_URL` (the registered callback URL, defaulting to
`http://127.0.0.1:8000/api/v1/github/oauth/callback`) and a valid Fernet
`GITHUB_TOKEN_ENCRYPTION_KEY` in the repository root `.env`, then restart the
backend. Open the GitHub view in the activity bar and refresh the connection
after completing OAuth. If the panel reports that authorization expired or was
revoked, choose **Reconnect GitHub** and complete the popup flow. GitHub tokens
are stored encrypted in the local SQLite database and are refreshed by reconnecting.

In a browser, `Open Folder...` asks for an absolute local path because browser
security does not expose the native Windows folder picker. Set
`MANTIS_WORKSPACE_ROOTS` in `.env` to a semicolon-separated allowlist for a
restricted deployment.

The Electron shell and its TypeScript files are included. Its launcher starts the
Mantis backend on port 8001.

Use one command from `frontend/mantis`. It builds the renderer, starts FastAPI with the repository `.venv` on `127.0.0.1:8001`, waits for `/health`, and then opens the Electron desktop window:

```powershell
cd D:\ai_agents\frontend\mantis
npm.cmd run desktop
```

The desktop shell owns the backend process it starts and cleans it up when the last AI Agent window closes. It uses the native Windows folder picker through the preload bridge. The production renderer always calls `http://127.0.0.1:8001`; it does not depend on a separately running Vite server.

For renderer-only development, use port `5173` and keep FastAPI on `8001`:

```powershell
cd D:\ai_agents\frontend\mantis
$env:VITE_BACKEND_URL = "http://127.0.0.1:8001"
npm.cmd run dev
```

The browser path is the supported core workflow; Electron is an optional shell.

The backend is loopback-only and creates a fresh session token at each startup.
The renderer obtains it through the local session bootstrap (or Electron
preload) and sends it on protected API and WebSocket operations. Do not expose
the backend port outside the local machine.

## Current scope

- Workspace open, file tree, file read/save, search, Monaco editing, and explicit Python/JavaScript run output.
- Ask and Plan modes routed through the A06 Development Agent and the centralized model gateway.
- Edit Mode is available from the assistant panel and requires approval before any disk change. Agent Mode remains marked pending and does not execute autonomous commands.
- Edit proposals support active/selected code context, multiple file changes, new files, real diff counts, reject/accept per file, accept/reject all, stale-file checks, unsaved-buffer protection and checkpoint undo.
- Conversations are persisted locally by the backend; API credentials are never stored in history.
- The terminal accepts direct user commands in the authorized workspace; AI-initiated commands, autonomous Git mutations, frontend dashboard, LSP, debugger, and production packaging are not included.

See [../../docs/mantis/ARCHITECTURE.md](../../docs/mantis/ARCHITECTURE.md) and [../../docs/mantis/DEVELOPMENT.md](../../docs/mantis/DEVELOPMENT.md).
