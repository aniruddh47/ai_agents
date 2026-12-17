# Mantis Project Audit — Executive Summary

Audit date: 2026-12-12 (Asia/Calcutta)

## Scope and method

This is a static, read-only audit of `D:\ai_agents`. Existing source files, dependencies, branches, runtime databases, and uncommitted work were not changed. The audit inspected repository-owned files while excluding generated or third-party contents (`node_modules`, virtual environments, `__pycache__`, `.git`, build/dist/cache/report directories). API credentials and private `.env` values were not read into the audit.

## Verified repository facts

| Item | Finding |
|---|---|
| Git branch | `aniruddh` (matches expected branch) |
| Python target | README and manifests specify Python 3.12.x; `.venv` exists; exact interpreter was not executed for this read-only audit |
| Backend | FastAPI/Uvicorn under `backend/`, entry point `backend.main:app` |
| Frontend | React + TypeScript + Vite under `frontend/mantis/src` |
| Desktop | Electron shell under `frontend/mantis/electron` |
| Provider | Groq through LiteLLM; base URL is configured as `https://api.groq.com/openai/v1` |
| Primary Mantis model | `openai/gpt-oss-20b` for reasoning/planning; Qwen is also configured for general/coding profiles |
| Agent framework | LangGraph is declared and used in bounded development workflows; `backend/workflows` is still a future-work placeholder |
| API security | Loopback binding, per-process development token, CORS/origin checks, workspace/path policy and redaction are present |
| Persistence | SQLite stores conversations, agent tasks, durable run events/actions/checkpoints and history in local application data |

## Inventory statistics

The included inventory contains 229 files and 47 project directories. It includes 175 source files, 112 Python files, 53 TypeScript/TSX files, 5 JavaScript-family files, 58 test files, 29 documentation/text files and 15,816 source lines. Exact per-file data is in `02_COMPLETE_FILE_INVENTORY.csv`.

## Architecture conclusion

Mantis is a functional local browser/Electron development IDE backed by FastAPI. The reusable core is the backend boundary: `backend/api/development.py` -> workspace/context/edit/agent services -> `ModelGateway` -> Groq/LiteLLM. The renderer owns editor, explorer, terminal, Git, assistant and settings UI through a typed API client. Electron is a secure thin shell for native workspace selection and desktop launch.

The codebase has two adjacent generations: the original Phase 1 reusable agent framework (`backend/core`, `backend/agents/sample_agent`) and the newer Mantis A06 development surface (`backend/agents/development`, `backend/services`, durable run/worker services). The latter is the migration source for a VS Code extension.

## Highest-value findings

1. **Reusable now:** provider abstraction, `ModelGateway`, workspace policy, context redaction, edit proposal/checkpoint logic, conversation services, run persistence, and most REST contracts.
2. **Partially reusable:** React renderer components can move into a VS Code Webview, but filesystem, editor, terminal, diagnostics, Git and workspace actions should be adapted to VS Code APIs rather than duplicated.
3. **Agent maturity:** Ask/Plan/Edit are bounded and approval-aware. Agent Mode has repository tools, planning, proposal and approval flow, but it is not yet a complete autonomous coding loop with verification/self-correction.
4. **Current operational risk:** Groq is a remote rate-limited dependency. A failed worker can leave a stale UI state unless the run-state reconciliation path is correct; the durable run database and supervisor are therefore critical extension integration points.
5. **Security:** the project has meaningful local protections, but an extension deployment needs explicit per-workspace permissions, native approval UX, transport lifecycle management and multi-window ownership rules.

## Readiness assessment

| Target | Readiness | Reason |
|---|---|---|
| Browser Mantis | Functional foundation | Real workspace, editor, terminal, Git, chat and approval paths exist; several features remain partial |
| Electron Mantis | Foundation present | Secure preload and native folder selection exist; full desktop click-through requires runtime verification |
| VS Code extension | Good backend reuse, frontend adapter required | Keep agent/provider services; replace IDE-owned surfaces with VS Code APIs |
| Autonomous coding agent | Partial | Bounded LangGraph/tool/approval workflow exists; durable recovery and corrective verification are incomplete |

## Recommended first implementation phase

Build a thin VS Code extension host and Webview adapter around the existing local FastAPI backend. Keep Mantis agent/model logic server-side, pass active editor/selection/dirty-buffer context explicitly, and implement native `WorkspaceEdit`, diff, terminal, diagnostics and Git adapters before expanding autonomy.

## Deliverables

This directory contains the complete numbered audit, CSV inventories and coverage report. The generated root-level report archives were removed after their contents were verified against the retained documentation.
