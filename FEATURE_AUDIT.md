# Mantis Feature Audit

Initial audit for the current `aniruddh` branch. This checklist is updated as functionality is implemented and verified.

| Feature | Current Status | Root Cause | Required Fix | Test Status |
|---|---|---|---|---|
| Electron shell and secure preload | Working | Secure BrowserWindow and narrow preload bridge exist | Keep IPC allowlist and validate inputs | Electron launch verified |
| Native workspace selection | Working | Electron dialog and workspace API are connected | Add close/recent workspace persistence | Open workspace API verified |
| Workspace file tree | Partially Working | Files are listed/opened and create-file/create-folder/refresh are connected, but full context-menu CRUD and filesystem watching are absent | Add rename/delete/copy/paste UI and watch support | CRUD service tests pass |
| Monaco editor | Partially Working | Tabs, syntax language mapping, save and dirty state exist | Add editor commands, save-all, conflict detection and settings | Typecheck/build pass |
| Global search | Partially Working | Text search and clickable results exist | Add filename, filters, replace, cancellation and line navigation | Search API test passes |
| Code execution | Working | Explicit Python/JavaScript run endpoint with bounded process execution | Add stop/restart UI and configured run profiles | Python runner test and live endpoint verified |
| Interactive terminal | Working | WebSocket PowerShell session now connects to the authorized workspace | Add multiple named sessions, resize and stronger approval policy | Integration terminal test passes |
| Git source control | Partially Working | Real branch/status/diff/stage/unstage service and panel exist | Add commit/branch/fetch/pull/push flows with confirmation | Synthetic Git service test passes |
| Ask mode | Working | A06 uses ModelGateway with GPT-OSS 20B and current-file context | Add streaming/cancellation/Markdown rendering | Mock and live smoke tests pass |
| Plan mode | Working | Ask/Plan requests run through a bounded LangGraph StateGraph and GPT-OSS 20B | Add explicit structured plan schema and progress events | Route and gateway tests pass |
| Edit mode | Working with approval boundary | A bounded LangGraph validates the workspace, requests GPT-OSS structured changes, computes real diff statistics, and waits for explicit approval | Durable pending-task registry and full desktop click-through remain | Synthetic single/multi-file, reject, stale, unsaved, traversal, checkpoint and undo tests pass; one live GPT-OSS proposal passed |
| Agent mode | Partially Working | LangGraph workflow now validates workspace, runs repository inspection tools, creates a plan/proposal, waits for approval, and applies approved changes | Add durable checkpointing, live cancellation, approved test execution, and corrective loops | Synthetic Agent workflow/approval test passes |
| Agent task recovery | Working for approval-required tasks | SQLite persists pending plans, questions, commands, approvals and applied checkpoints; startup reopens the resolved workspace root | Add automatic resume for interrupted model calls and a task-history UI | Restart recovery tests pass |
| AI context references | Partially Working | `@file`, `@workspace`, `@terminal` basics exist and Edit Mode can include the active/selected buffer | Add ranking, inspect/remove UI and Git/problems context | Route tests pass |
| Persistent code index | Working for lexical and symbol search | SQLite stores file hashes, symbols and overlapping chunks; FTS5 handles search and indexed context; watcher/mutations refresh it incrementally | Add embeddings/vector retrieval and additional language parsers | Unit, context, API and frontend checks pass |
| PostgreSQL shared storage | Implemented; server validation pending | Configuration enables automatic schema creation and PostgreSQL implementations for conversations, memory, tasks, checkpoints, history, diagnostics and code index | Install/configure a local PostgreSQL server and run live integration tests | SQLite fallback suite passes; PostgreSQL server unavailable in this environment |
| Settings | Partially Working | Editor font size and word wrap persist locally | Add terminal, interpreter, timeout and AI preference controls | Typecheck/build pass |
| Conversation history | Working backend/basic client persistence | Local SQLite stores workspace/general conversations, messages, usage metadata and redacted content; latest conversation reloads on startup | Add richer history picker/rename/delete controls in the assistant UI | Persistence/reopen/redaction integration test passes |
| Project memory | Working with approval boundary | A06 proposes verified add/update/remove facts; SQLite persists pending proposals by resolved workspace path; approval updates `.mantis/memory.md` and rejection leaves it unchanged | Add editing and richer memory categorization | Unit, API and assistant component tests pass |
| Problems/diagnostics | Not Implemented | No diagnostics service exists | Add supported syntax/type checks | Pending |
| Security boundaries | Partially Working | Workspace traversal and sensitive-file checks exist | Add terminal/tool approval, auth and symlink/junction tests | Workspace security tests pass |

Only features marked Working have been verified end-to-end. Remaining items are intentionally reported as incomplete rather than represented as mock success states.
