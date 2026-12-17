# Mantis Development Agent (A06)

Mantis provides Ask and Plan modes plus an approval-based Edit Mode through the shared `ModelGateway`. A06 uses Anthropic Claude exclusively in production, with Auto/Haiku/Sonnet/Opus selection and cross-provider fallback disabled. Live Claude calls remain disabled until explicitly authorized and positively budgeted. Workspace files are selected by the backend context service and secrets are excluded before model submission.

Edit Mode uses a bounded LangGraph workflow and structured Pydantic change sets. It never writes before approval, validates hashes and workspace paths, protects unsaved buffers, creates hash-aware checkpoints, supports reject/partial multi-file approval and conflict-aware undo. Conversation messages are persisted locally in SQLite with credential-pattern redaction. Agent Mode remains bounded and approval-based; autonomous command execution, AI-initiated tests, streaming and corrective loops remain reserved for later phases. The separate Run action supports only explicit Python/JavaScript file execution with a timeout and bounded output.

Project memory is stored in `.mantis/memory.md`. The agent can propose verified add, update, and remove facts, but every proposal remains pending until the user approves it. Pending proposals are persisted in the per-user Mantis SQLite database, keyed by the resolved workspace path, so they survive backend restarts. Duplicate facts, missing update targets, and credential-like values are rejected before a proposal is created.

Agent Mode approval tasks are also persisted in the per-user Mantis SQLite database. Pending plans, clarification requests, command approvals, proposed edits, and applied checkpoints are restored with a fresh workspace registration after a backend restart. Running model work is not resumed automatically; it is safely marked as interrupted rather than continuing an unseen model call. Proposed edits are revalidated against current file hashes before approval.

Mantis maintains a persistent SQLite code index per workspace. It stores file hashes and metadata, Python/JavaScript/TypeScript symbols, and overlapping text chunks in an FTS5 index. Workspace open, file mutations, and the watcher refresh the index incrementally. Indexed search powers the Search panel, `@symbol` Quick Open, Agent Mode search tools, and ranked `@workspace` AI context. Sensitive files and ignored paths are excluded.

When `configs/database.yaml` has `synchronization: true`, application data and the code index are stored in PostgreSQL instead. Startup creates all required tables and indexes automatically for shared multi-user deployments.

