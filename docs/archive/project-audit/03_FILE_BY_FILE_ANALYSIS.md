# Focal File Analysis

This document provides implementation-level analysis for principal files. The machine-readable 02_COMPLETE_FILE_INVENTORY.csv lists all 229 included files with extension, size, line count, category and sensitive-content treatment. The focal analysis covers the files that define runtime behavior; tests, configuration, documentation and assets are cataloged by purpose.

## Core backend files

| File | Responsibility | Important interfaces | Dependencies/state | VS Code classification |
|---|---|---|---|---|
| backend/main.py | FastAPI app factory, service graph, router registration, lifecycle, health/session/model/registry routes | create_app(...), registry builder and startup/shutdown handlers | Settings, ModelCatalog, ModelGateway, services and supervisor | REUSE AS IS behind extension lifecycle |
| backend/api/development.py | Large controller for workspace, files, search, Git, terminal, watcher/LSP/run, conversations, chat, edits and agent runs | Route functions at lines 99–1215; _raise_http and model error mapping | Pydantic schemas, token dependency, workspace/Git/agent services | REUSE WITH ADAPTER; split later |
| backend/agents/development/agent.py | A06 development agent facade for chat/plan and structured workflows | DevelopmentAgent methods and mode selection | ModelGateway, ContextService, IntentRouter, schemas | REUSE AS IS server-side |
| backend/agents/development/workflow.py | Bounded LangGraph StateGraph construction and node transitions | graph builder and workflow nodes | LangGraph, development state, model service | REUSE AS IS; add durable events |
| backend/agents/development/state.py | Typed state passed through development workflow | state fields for request/context/response | request/context/response data | REUSE AS IS |
| backend/agents/development/schemas.py | Pydantic contracts for workspace, file, search, run, chat, edit, task, command and Git operations | EditRequest, ChangeSet, AgentTaskResponse, DevelopmentChatRequest | Pydantic validation and literal enums | REUSE AS IS/share contract |
| backend/services/agent_loop.py | Bounded multi-step model/tool loop, budgets, repeated failure handling, approval boundaries | state initialization, dispatch and termination helpers | ModelGateway, RepositoryTools, run/checkpoint/task stores | REUSE WITH ADAPTER |
| backend/services/agent_service.py | Task creation, state refresh, pause/resume/cancel, answer, approvals, rejection, undo and command decisions | task lifecycle methods used by API | AgentTaskStore, RunStore, Supervisor, Edit/Checkpoint/Workspace services | REUSE WITH ADAPTER |
| backend/services/agent_supervisor.py | Isolated worker launch/stop, project venv selection, logs, recovery and heartbeat monitor | start, stop, recover and heartbeat methods | subprocess, RunStore and backend.worker | REUSE WITH ADAPTER |
| backend/worker.py | Fresh-process run reconstruction, heartbeat, agent execution and durable state/event writes | run_worker, heartbeat and save helpers | settings, providers, services and RunStore | REUSE AS IS server-side |
| backend/providers/model_gateway.py | Approved profile/model policy, provider selection, completion, retries, JSON parsing, usage and latency | complete, catalog/model health methods | ModelCatalog, BaseProvider and settings | REUSE AS IS |
| backend/providers/groq_provider.py | LiteLLM-backed Groq completion and model validation | provider completion/validation methods | LiteLLM, Groq API and normalized errors | REUSE AS IS; never move key into extension |
| backend/providers/errors.py | Maps provider/SDK failures to stable categories | error normalization and redaction helpers | security redaction | REUSE AS IS |
| backend/services/workspace_service.py | Workspace registration/trust, path resolution, sensitive-file checks, file CRUD and search | open/list/read/save/create/move/copy/delete/search | filesystem and security helpers | REUSE AS IS for policy |
| backend/services/context_service.py | Bounded relevant-file context and secret filtering | context collection helpers | WorkspaceService, redaction and size limits | REUSE AS IS; add editor buffer input |
| backend/services/edit_service.py | Structured proposal, validation, diff counts, apply/reject/undo orchestration | ChangeSet and ProposedChange workflow | workspace/checkpoint/gateway/schemas | REUSE WITH ADAPTER |
| backend/services/checkpoint_service.py | Original/applied hashes, checkpoint storage and conflict-aware restoration | checkpoint/restore/hash helpers | filesystem and persisted metadata | REUSE WITH ADAPTER/native WorkspaceEdit |
| backend/services/run_store.py | SQLite WAL persistence for runs/events/actions/checkpoints/plan items | save_state, set_status, event/action methods and replay | sqlite3, locks and redaction | REUSE AS IS; correlate window/workspace IDs |
| backend/services/agent_task_store.py | SQLite task state for approvals and task history | save/load state | sqlite3 and redaction | REUSE AS IS |
| backend/services/conversation_service.py | Conversation/message CRUD and usage persistence | conversation CRUD methods | sqlite3 and Pydantic messages | REUSE AS IS |
| backend/services/git_service.py | Validated Git subprocess operations | status/diff/stage/commit/branch/remote/history methods | subprocess, WorkspaceService and checkpoints | Reuse policy; VS Code SCM should own UI |
| backend/services/terminal_service.py | User-owned interactive shell session backend | WebSocket session/input/resize/close | pywinpty/subprocess and workspace path | Prefer VS Code Terminal |
| backend/services/execution_service.py and code_runner.py | Bounded Python/JavaScript buffer execution | run code, timeout and output limits | subprocess/interpreters and secret-safe env | Keep as optional backend tool |
| backend/core/security.py | Session tokens, origins, redaction, path and sensitive-file policy | token/origin/redaction/path helpers | hmac, secrets, pathlib and regex | Extend with extension trust/permissions |
| backend/core/config.py | Settings and model/provider catalog loading | Settings and ModelCatalog | pydantic-settings, YAML and environment | REUSE AS IS |
| backend/core/base_agent.py, agent_registry.py, schemas.py, exceptions.py | Reusable framework contracts, registry metadata, shared exceptions and health schemas | BaseAgent, AgentRegistry and FrameworkError subclasses | Pydantic/settings | REUSE AS IS |
| backend/tools/repository.py | Validated agent repository tools: list/read/search/inspect/dependencies | RepositoryTools methods | WorkspaceService | REUSE; add native diagnostics/symbol tools |

## Frontend and desktop files

| File | Responsibility | Reuse decision |
|---|---|---|
| frontend/mantis/src/App.tsx | Browser IDE composition, bootstrap, editor tabs, effects, WebSockets, panels and settings | Split; Webview UI reusable, native actions replaced |
| frontend/mantis/src/stores/useMantisStore.ts | Zustand workspace/files/tabs/dirty editor state and settings | Reuse selectively; VS Code document version is authority |
| frontend/mantis/src/components/UnifiedAssistantPanel.tsx | Ask/Plan/Edit/Agent UI, progress, approvals and Monaco diff | Reuse in React Webview with host message adapter |
| frontend/mantis/src/components/TerminalTabsPanel.tsx | xterm tabs and terminal WebSockets | Replace with VS Code Terminal unless custom output is needed |
| frontend/mantis/src/components/GitPanel.tsx | branch/status/diff/stage UI | Replace/augment with Source Control API |
| frontend/mantis/src/components/ProductivityPanel.tsx | TODO/dependencies/history/help panels | Reuse presentation; source data can come from VS Code APIs |
| frontend/mantis/src/services/api.ts | typed fetch, session token, REST wrappers and SSE parser | Reuse protocol types; extension host should own lifecycle/auth |
| frontend/mantis/src/types/models.ts | TypeScript API/UI models | Reuse/generate from Pydantic contracts |
| frontend/mantis/src/theme/*, styles.css, brand.ts, i18n.ts, utils/* | renderer visual and pure helper layer | Mostly reusable in Webview |
| frontend/mantis/electron/main.ts and preload.ts | secure BrowserWindow, native folder picker and IPC bridge | VS CODE NATIVE REPLACEMENT |
| frontend/mantis/src/services/lsp.ts | LSP WebSocket bridge client | Prefer VS Code language APIs; keep only for remote/custom LSP |
| frontend/mantis/e2e/* and src/**/*.test.* | browser/component/utility tests | Reuse concepts; add extension-host tests |

## Agent scaffolds and planned packages

The directories under backend/agents/business_development, commercial_estimation, tender_scope, solution_architect, ui_ux_design, testing_qa, code_review_security, knowledge_brand, model_router and master_architecture contain package initializers and short README placeholders. Configuration marks most as planned; they are not evidence of implemented agents. backend/agents/sample_agent is the offline example with its own workflow, tools, schemas and tests.

## Complete inventory coverage

Every included file is listed in 02_COMPLETE_FILE_INVENTORY.csv. For each source file it records language by extension, line count, category, and this document’s focal tables or category roles. Every documentation, configuration, asset, test and script file is included there with its purpose category. No source file was silently omitted; excluded generated/third-party directories and the bytecode-only src/company_platform tree are documented in 01_COMPLETE_FOLDER_STRUCTURE.md and 26_AUDIT_COVERAGE_REPORT.md.

