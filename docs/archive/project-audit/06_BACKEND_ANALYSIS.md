# Backend Deep Analysis

## Composition

backend/main.py builds Settings, ModelCatalog, ModelGateway, DevelopmentAgent, WorkspaceService, ContextService, ConversationService, CheckpointService, GitService, TerminalService, ExecutionService, AgentTaskStore, RunStore and AgentWorkerSupervisor, stores them in app.state, and includes the development router. The router is the controller boundary and delegates filesystem, Git, execution, conversation and agent behavior to services.

## API inventory summary

The route decorators yield 83 development routes: health/capabilities/model-health, workspace roots/templates/open/files/file/preview/CRUD/dependencies/todos/history, diagnostics, Git status/diff/stage/unstage/discard/commit/init/branches/merge/rebase/stash/remote/history/show/blame, terminal/watch/LSP/run/task WebSockets, conversations, chat, edit proposal/apply/reject/undo and durable agent start/history/runs/control/events. The exact method/path/handler/line table is in 23_API_ENDPOINT_INVENTORY.csv.

## Validation and errors

Pydantic models in backend/agents/development/schemas.py enforce lengths, enums and structured payloads. API helper _raise_http maps FrameworkError codes to 400/403/404/409; model errors are categorized separately. Workspace and sensitive-file errors are denied before service mutation. WebSockets handle disconnects and stream/event routes use replay or incremental events.

## Service responsibilities

- WorkspaceService: workspace identity, trust/root policy, path resolution, sensitive/ignored/binary/size checks, file and search operations.
- ContextService: bounded relevant context and redaction before model calls.
- EditService: structured change proposal, per-file validation, hash/diff accounting, approval apply/reject.
- CheckpointService: original/applied content and hashes, conflict-aware rollback.
- GitService: direct Git subprocess calls behind path/workspace policy; the UI supports only a subset confidently.
- TerminalService: user shell session over WebSocket, separate from autonomous agent command approval.
- ExecutionService/CodeRunner: direct Python/JavaScript execution with timeout/output limits.
- ConversationService/History/Diagnostics/Productivity: local persistence and project navigation data.
- AgentService/AgentLoop/AgentSupervisor/RunStore: task lifecycle, worker isolation, durable event journal and recovery.

## Async/background behavior

FastAPI handlers are async, but several services call subprocess/filesystem/SQLite operations synchronously. Worker processes isolate long agent work. Heartbeats and stale-run recovery reduce orphan risk. The main remaining concern is consistent terminal status persistence on worker/provider failure.

## Reusability

The backend is the primary VS Code reuse layer. The extension should use a versioned typed client and keep access checks server-side. Large development.py should eventually be split by resource without changing the public route contract.

