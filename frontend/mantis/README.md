# AI Agent

AI Agent is the desktop development workspace for the AI Agent project. M4 adds approval-based GPT-OSS code editing, real Monaco diffs, hash-aware checkpoints, conflict detection, undo and local conversation persistence while retaining the secure Ask/Plan foundation.

## Prerequisites

- Python 3.12.x with the repository `.venv` configured.
- Node.js 20+ and npm.
- A local `.env` containing the approved Groq key when live assistant calls are required.

## Run AI Agent

For the browser frontend, start FastAPI and Vite in separate terminals. From the repository root, start FastAPI on port `8001` (the default Vite proxy target):

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --port 8001
```

Then from `frontend/mantis`, start Vite:

```powershell
 npm.cmd run dev
```

Open `http://127.0.0.1:5173/`. Vite proxies `/api` to `http://127.0.0.1:8001` by default. Set `VITE_BACKEND_URL` before starting Vite if FastAPI uses another port.
The backend serves the Mantis workspace, Git source control, and GitHub integration
APIs used by the frontend.

To enable GitHub OAuth, set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`,
`GITHUB_CALLBACK_URL` (the registered callback URL, defaulting to
`http://127.0.0.1:8001/api/v1/github/oauth/callback`) and a valid Fernet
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

## Extension Marketplace

Open the puzzle-piece icon in the activity bar to browse the 56 first-party entries (the original 30 plus 26 advanced entries). The Extensions API supports catalog search and category sorting, install/uninstall, enable/disable, configuration, updates, and execution logs. The SQLite store is created automatically at `%LOCALAPPDATA%\Mantis\extensions.sqlite3` on Windows (or under the current home directory on other platforms). User-profile and workspace-path scopes are stored separately.

Marketplace entries are built-in Mantis integrations; the marketplace does not download or import third-party code. JSON formatting, the configured-model AI actions, public GET/HEAD REST checks, and read-only Docker container listing have runnable implementations. Language, Source Control, GitHub, diagnostics, and Markdown entries expose capabilities already hosted by Mantis. PostgreSQL and MongoDB entries currently persist connection settings but do not query databases; those require isolated database drivers. Arbitrary extension packages and deployment execution are not enabled.

The profile selector creates separate local extension profiles in the browser and sends the selected profile ID with extension and agent requests. The application does not currently have authenticated user accounts; these local profiles separate preferences on one browser, but are not an authentication or authorization boundary. Use separate OS/browser profiles for separate local users.

The advanced catalog adds read-only project search, masked secret scans, code metrics, dependency inventories, local license/workflow/permission checks, environment-key inventory, log filtering, coverage XML reading, notebook preview, task discovery and profile-scoped project notes. GitHub Actions status and pull-request comments use the existing GitHub API integration. Install and configuration data continue using the existing extension database; no migration is required.

Execution stays deliberately limited where this app has no safe runtime or team identity layer: notebooks are inspected but not executed; coverage is read from an existing `coverage.xml`; dependency installation/removal is unavailable; vulnerability checks run `pip-audit` against `requirements.txt` only after the user confirms its public advisory lookup. Task Runner lists commands but leaves execution to the existing terminal; workflow YAML is validated but not written or dispatched. Performance analysis and multi-agent orchestration return model-generated advice/plans rather than profiling code or launching agents. MCP, SSH, live collaboration and shared terminals are unavailable until secure isolated runtimes and authenticated team accounts exist. Team task view currently reads workspace TODOs; review comments use the existing general pull-request comment API.

Enabled JSON and AI analysis extensions are discoverable by Agent Mode. The agent can call only the non-mutating JSON/AI extension tools; other extensions remain integrated through their existing Mantis views. API routes live under `/api/v1/extensions`.

See [../../docs/mantis/ARCHITECTURE.md](../../docs/mantis/ARCHITECTURE.md) and [../../docs/mantis/DEVELOPMENT.md](../../docs/mantis/DEVELOPMENT.md).
