# Mantis Complete Project Handover

This standalone handover describes the audited `D:\ai_agents` repository for an engineer who does not have the original repository open.

## 1. Overview and current status

AI Agent is a local Python/React/Electron development platform. Mantis is the A06 Development Agent client. The backend is FastAPI on loopback, the frontend is React/Vite, and Electron supplies a secure desktop shell. The branch at audit time is `aniruddh` with pre-existing uncommitted changes. The project is a functional foundation, not a finished autonomous coding IDE.

## 2. Stack and commands

Python dependencies are pinned in `requirements.txt` (FastAPI, Uvicorn, Pydantic, LiteLLM, LangGraph, PyYAML, pytest and Windows process helpers). Frontend dependencies are in `frontend/mantis/package.json` and lockfile. Documented browser startup is `scripts/start-mantis.ps1` with FastAPI default port 8001 and Vite default port 5173. `.env` supplies provider/session/workspace settings; its contents are private.

## 3. Important files

- `backend/main.py`: app factory, settings, service construction, router registration, lifecycle, health/session/model/agent registry endpoints.
- `backend/api/development.py`: large Mantis router for workspace, file, search, Git, terminal/watch/LSP/run, conversation, chat, edit and durable agent-run APIs.
- `backend/agents/development/agent.py`: A06 development agent façade and mode execution.
- `backend/agents/development/schemas.py`: Pydantic request/response/state/change/task models.
- `backend/services/workspace_service.py`: workspace registration, path and sensitive-file policy, file operations.
- `backend/services/context_service.py`: bounded, redacted project context.
- `backend/services/edit_service.py` and `checkpoint_service.py`: proposal validation, diff stats, apply/reject/undo and hash/conflict checks.
- `backend/services/agent_loop.py`, `agent_service.py`, `agent_supervisor.py`, `run_store.py`, `run_workspace.py`, `backend/worker.py`: bounded agent execution, subprocess workers, durable events and recovery.
- `backend/providers/model_gateway.py`, `groq_provider.py`, `adapters.py`, `errors.py`: model policy/provider boundary.
- `frontend/mantis/src/App.tsx`: renderer composition and workspace/editor/terminal/WebSocket orchestration.
- `frontend/mantis/src/services/api.ts`: typed REST/SSE client and session-token handling.
- `frontend/mantis/src/components/UnifiedAssistantPanel.tsx`: assistant modes, task progress, approvals and diff UI.
- `frontend/mantis/electron/main.ts`/`preload.ts`: secure native shell and folder picker.

## 4. Prompt lifecycle

```text
User -> React assistant -> typed API client -> authenticated FastAPI route
-> schema/path/workspace validation -> intent/mode selection
-> ContextService/WorkspaceService -> bounded LangGraph/agent workflow
-> ModelGateway -> Groq/LiteLLM -> normalized response
-> proposal/checkpoint or answer -> SQLite/run event -> REST/SSE/UI
```

Ask and Plan are read-only. Edit creates a structured `ChangeSet`, waits for approval, validates hashes/dirty paths, applies selected changes and supports checkpoint-aware undo. Agent Mode inspects repository tools, creates a proposal and waits for approval; it is bounded and not a free-running test/fix system.

## 5. Model communication

YAML defines approved profiles. A06 commonly uses `reasoning` -> `openai/gpt-oss-20b`, with fallback disabled in the Mantis development path. Groq is called through LiteLLM and errors are normalized. Never put the key in Webview code. Rate limits are real external state and can fail a worker even when backend health is 200.

## 6. Tools and persistence

Repository tools list/read/search/inspect/dependency-scan. Backend services provide file CRUD, search/replace, bounded Python/JavaScript run, user terminal WebSocket, Git operations, history, diagnostics, LSP bridge and conversations. The agent must not be assumed to have every backend capability: autonomous command/test/Git execution remains restricted or incomplete. SQLite stores conversations, tasks and durable runs; the run schema includes event/action/checkpoint/plan tables.

## 7. Security controls

Loopback binding, per-process token authentication, CORS/origin checks, workspace trust/root policy, path traversal/link checks, sensitive-file filters, size/encoding limits, redaction and Electron context isolation are present. A VS Code extension must add extension-trust/permission UX, per-window backend ownership, native document version checks, and explicit approval for terminal/Git/tool operations.

## 8. Known issues and migration implications

The API router and renderer are large orchestration points. Run status has multiple persistence paths and must reconcile worker failure with UI state. Context is bounded and redacted but has no semantic index/RAG/LSP symbol ranking. Diagnostics, debugger, streaming completeness, native extension packaging and a full corrective autonomous loop remain incomplete.

## 9. Recommended VS Code strategy

Create a thin TypeScript extension host that starts/owns the local backend, exposes a React Webview chat view and adapts native VS Code APIs. Keep Python agent/model/workspace policy centralized. Pass active editor text, selection, document version and dirty state explicitly. Use `WorkspaceEdit`/native diff for proposal application, VS Code terminals for user commands, diagnostics APIs for Problems, and Git/source-control APIs for native integration. Correlate every backend run to a workspace/window and implement stop/retry/error state transitions in the extension bridge.

## 10. Next development steps

1. Freeze and test the backend/API contract and durable run state transitions.
2. Add the extension manifest, extension host lifecycle manager and typed message protocol.
3. Port the assistant UI into a Webview while replacing editor/filesystem/terminal actions with VS Code adapters.
4. Implement native diff/approval/undo with dirty-buffer and document-version protection.
5. Add diagnostics/Git/context adapters and end-to-end extension tests.
6. Only then expand autonomous planning, verification and bounded corrective loops.

The remaining numbered documents contain the detailed inventory, API matrix, mode analysis, security/error tables, dependencies, technical debt and roadmap supporting this handover.
