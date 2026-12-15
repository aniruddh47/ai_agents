# Mantis Feature Audit

Initial audit for the current `aniruddh` branch. This checklist is updated as functionality is implemented and verified.

## Advanced coding feature coverage

The request for 12 coding features was compared against the existing index, context service, approval-based agent, verification service, and extension catalog. Feature entry points are now integrated into the unified assistant. The table distinguishes those workflows from capabilities that still need dedicated analysis logic or stronger validation.

| Requested feature | Current status | Evidence and remaining work |
|---|---|---|
| Inline autocomplete | Implemented; provider validation pending | Monaco ghost text calls the configured model through a workspace-validated backend route; 400 ms debounce, cancellation, a bounded 30-second cache, context retrieval, secret redaction, accept/dismiss via Monaco. Automated route/security tests pass; live provider interaction has not been exercised. |
| Next edit suggestions | Partial | `/next-edit` reads staged and working-tree Git diffs, then uses the existing proposal and approval workflow to suggest related edits. Unsaved buffers without a Git diff and proactive background detection are not covered. |
| AI refactoring | Partial | `/refactor` uses selection/file context and existing approval diffs. Behavior-preservation is model-guided rather than proven by generated regression tests. |
| Code review mode | Partial | Read-only review API returns severity, confidence, evidence, why it matters, and suggested fixes; locations are validated against retrieved workspace files and line ranges. Each finding has a request-fix action that enters the approval workflow. Automatic review of every changed file still requires explicit context. |
| Debug mode | Partial | Read-only structured root-cause analysis validates affected source locations and labels fixes unverified; the UI offers a request-fix action that uses approved diffs and project verification. Terminal output can be pasted or supplied to the API; automatic terminal capture and a repeated rerun panel remain absent. |
| Test mode | Partial | Test Explorer detects and runs configured test tasks with visible output and summarizes pass/fail/skip counts reported by common runners; `/test` requests framework-aware tests through proposal diffs and approved verification. Per-test result parsing and dedicated no-overwrite conflict handling remain absent. |
| Code documentation | Partial | `/docs` generates a workspace-aware proposal through the existing diff review. README setup instructions and generated-doc preview do not have a dedicated workflow. |
| Architecture understanding | Partial | Cached project summaries, repository maps, symbol/chunk indexing, and context retrieval power `/architecture`; a read-only architecture inventory endpoint exposes files, symbols, and project configuration. No explicit relationship graph or flow browser is provided. |
| Semantic code search | Partial | Workspace SQLite/FTS symbol and chunk retrieval supports natural-language term fallback, line references, and `/search --folder … --ext …` filters. Embeddings are not configured. |
| Codebase Q&A | Partial | Existing assistant uses bounded indexed context; shared prompts require workspace-relative file/line citations, mark inference, and state when evidence is insufficient. Answer-quality evaluation across request flows remains pending. |
| Duplicate code detection | Partial | `/duplicates` detects exact normalized five-line blocks, reports file/line locations, and automatically asks the agent for an extraction proposal shown as approval-reviewed diffs. Fuzzy similarity scoring remains absent. |
| Impact analysis | Partial | `/impact` reports indexed definitions, confirmed text references, likely tests, inferred importers, and one further heuristic import hop. A language-aware dependency graph and API consumer analysis remain absent. |

These statuses describe this branch after the feature request changes. The older audit below concerns general Mantis capabilities and may reflect an earlier snapshot.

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
| AI context references | Partially Working | `@file`, `@workspace`, `@terminal` basics exist and Edit Mode can include the active/selected buffer | Add ranking, inspect/remove UI and Git/problems context | Route tests pass |
| Settings | Partially Working | Editor font size and word wrap persist locally | Add terminal, interpreter, timeout and AI preference controls | Typecheck/build pass |
| Conversation history | Working backend/basic client persistence | Local SQLite stores workspace/general conversations, messages, usage metadata and redacted content; latest conversation reloads on startup | Add richer history picker/rename/delete controls in the assistant UI | Persistence/reopen/redaction integration test passes |
| Problems/diagnostics | Not Implemented | No diagnostics service exists | Add supported syntax/type checks | Pending |
| Security boundaries | Partially Working | Workspace traversal and sensitive-file checks exist | Add terminal/tool approval, auth and symlink/junction tests | Workspace security tests pass |

Only features marked Working have been verified end-to-end. Remaining items are intentionally reported as incomplete rather than represented as mock success states.
