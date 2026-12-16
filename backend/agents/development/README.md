# Mantis Development Agent (A06)

Mantis provides Ask and Plan modes plus an approval-based Edit Mode through the shared `ModelGateway`. A06 uses Anthropic Claude exclusively in production, with Auto/Haiku/Sonnet/Opus selection and cross-provider fallback disabled. Live Claude calls remain disabled until explicitly authorized and positively budgeted. Workspace files are selected by the backend context service and secrets are excluded before model submission.

Edit Mode uses a bounded LangGraph workflow and structured Pydantic change sets. It never writes before approval, validates hashes and workspace paths, protects unsaved buffers, creates hash-aware checkpoints, supports reject/partial multi-file approval and conflict-aware undo. Conversation messages are persisted locally in SQLite with credential-pattern redaction. Agent Mode remains bounded and approval-based; autonomous command execution, AI-initiated tests, streaming and corrective loops remain reserved for later phases. The separate Run action supports only explicit Python/JavaScript file execution with a timeout and bounded output.

