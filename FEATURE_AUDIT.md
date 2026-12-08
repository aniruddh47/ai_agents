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
| Edit mode | Working | Structured GPT-OSS proposals, Monaco diff review, per-file/all accept/reject, hash validation, checkpoints and undo are connected | Add richer multi-file context and persisted checkpoints | Synthetic proposal/apply/undo integration test passes |
| Agent mode | Partially Working | LangGraph workflow now validates workspace, runs repository inspection tools, creates a plan/proposal, waits for approval, and applies approved changes | Add durable checkpointing, live cancellation, approved test execution, and corrective loops | Synthetic Agent workflow/approval test passes |
| AI context references | Partially Working | `@file`, `@workspace`, `@terminal` basics exist | Add ranking, inspect/remove UI and Git/problems context | Route tests pass |
| Settings | Partially Working | Editor font size and word wrap persist locally | Add terminal, interpreter, timeout and AI preference controls | Typecheck/build pass |
| Conversation history | Not Implemented | Messages are in-memory Zustand state | Add local SQLite or equivalent persistence | Pending |
| Problems/diagnostics | Not Implemented | No diagnostics service exists | Add supported syntax/type checks | Pending |
| Security boundaries | Partially Working | Workspace traversal and sensitive-file checks exist | Add terminal/tool approval, auth and symlink/junction tests | Workspace security tests pass |

Only features marked Working have been verified end-to-end. Remaining items are intentionally reported as incomplete rather than represented as mock success states.
