# Mantis Implementation Report

## Scope and branch

The work was performed on the existing `aniruddh` branch. No branch was created and no commit, push, merge, or Git history rewrite was performed. The existing Mantis branding and light VS Code-style layout were retained.

## Implemented and verified

- Secure Electron shell with context isolation, sandboxing, disabled renderer Node integration, and a narrow preload API.
- Native workspace selection, workspace-relative file access, close-workspace action, file tree refresh, create-file, and create-folder actions.
- Monaco editor tabs, syntax language mapping, dirty state, save, Run action, line numbers, folding, bracket matching, and persisted font-size/word-wrap settings.
- Workspace search with clickable results.
- Bounded Python and JavaScript execution from the current editor buffer, with direct interpreter invocation, ten-second timeout, output limit, secret-stripped environment, and actual exit status.
- Interactive user-owned PowerShell terminal over a FastAPI WebSocket, rooted at the authorized workspace. AI workflows do not control this terminal.
- Git repository detection, branch/status display, diff display, stage, and unstage operations through validated direct Git subprocess calls.
- A06 Ask and Plan execution through a real LangGraph `StateGraph` and the existing LiteLLM/Groq `ModelGateway`.
- Approval-based Edit Mode with structured change sets, Monaco Diff Editor review, per-file/all accept/reject, source-hash validation, checkpoints, and conflict-aware undo.
- Bounded Agent Mode with real LangGraph validation, repository inspection tools, planning, structured proposal generation, cancellation state, and approval before changes.
- GPT-OSS 20B remains the only Mantis model and fallback is disabled for A06.
- Sensitive-file filtering and workspace traversal protections, including `.env.*`, key/certificate extensions, SSH keys, ignored folders, binary files, and size limits.
- Feature audit maintained in [FEATURE_AUDIT.md](FEATURE_AUDIT.md).

## Verification results

| Area | Actual result |
|---|---|
| Git branch | `aniruddh` |
| Python environment | Repository `.venv`, Python 3.12.x |
| Backend tests | 32 passed; warnings remain from Starlette/LangGraph and Windows subprocess cleanup in the WebSocket test |
| Frontend typecheck | Passed |
| Frontend tests | 2 passed |
| Frontend build | Passed; Vite reports a bundle-size advisory over 500 kB |
| Python dependency check | `pip check` clean |
| Live Groq model catalog | Both approved models active |
| Live GPT-OSS smoke test | Gateway and A06 success previously verified with `openai/gpt-oss-20b`; no fallback used |
| Run endpoint | Live Python buffer execution returned `success` and `live-run` |
| Terminal | Synthetic integration test executed `Write-Output terminal-ok` in a workspace session |
| Git | Synthetic repository reported branch/diff and successfully staged a file |
| Edit Mode | Synthetic proposal was reviewed, approved, written to disk, and undone through the API |
| Agent Mode | Synthetic repository was inspected, planned, proposed, approved, and changed through the API |
| Frontend API proxy | `/api/v1/models` returned HTTP 200 through Vite |

## Remaining limitations

The following are not falsely marked as complete:

- Agent Mode is implemented through the proposal/approval boundary, but durable checkpointing, live cancellation of in-flight model calls, approved test execution, and bounded corrective loops remain pending. Edit checkpoints are currently in-memory.
- LangGraph currently implements bounded Ask/Plan validation and model invocation, not the full autonomous tool/approval graph.
- Terminal supports interactive user commands, but multiple named sessions, resize messages, and a production-grade OS sandbox are not complete.
- Git supports status, diff, stage, and unstage. Commit, branch switching, fetch, pull, push, history, and confirmation dialogs remain pending.
- Explorer rename/delete/copy/paste and filesystem watch synchronization remain pending in the UI, although the backend service supports core CRUD/copy/move operations.
- AI streaming, cancellation, Markdown rendering, persistent chat history, code insertion, diagnostics/Problems, LSP, debugger, and checkpointed AI edits remain pending.
- Execution is bounded but is not a security sandbox; users should run only trusted workspace code.

## Run commands

Backend:

```powershell
cd D:\ai_agents
.\.venv\Scripts\Activate.ps1
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
```

Frontend:

```powershell
cd D:\ai_agents\frontend\mantis
$env:VITE_BACKEND_URL = "http://127.0.0.1:8001"
npm.cmd run dev
```

Open `http://127.0.0.1:5173`.

## Readiness

Mantis is ready for continued team integration as a functional Stage 1/Stage 2 foundation, not as a complete autonomous coding IDE. The remaining Edit/Agent, AI approval, Git mutation, diagnostics, persistence, and sandbox work must be completed and separately verified before declaring the full specification complete.

## Phase M4 update

M4 approval-based Edit Mode is now implemented on top of the existing workspace and gateway services. The edit proposal path uses a bounded LangGraph workflow, GPT-OSS 20B only with fallback disabled, structured Pydantic change sets, deterministic path/secret/binary/hash validation and real diff statistics. The Electron assistant exposes Edit Mode directly; proposals are reviewed in Monaco Diff Editor and can be accepted or rejected per file or as a set. Accepted changes are checkpointed, applied with rollback protection, refreshed in the explorer/editor, and can be undone with conflict detection. SQLite conversation history now survives backend restarts and redacts common credential patterns.

The M4 validation run on `aniruddh` recorded 39 passing backend tests, 3 passing frontend tests, a clean TypeScript check, a successful production build, clean `pip check`, and one bounded live Groq request that returned model `openai/gpt-oss-20b`, one validated pending change and no applied file mutation. Electron startup on the rebuilt bundle launched the `.venv` backend and received HTTP 200 from `/api/v1/development/health`; the owned process was then stopped. Native folder-picker interaction and the full click-by-click desktop editing workflow remain manual verification items.
