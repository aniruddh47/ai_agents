# Mantis Development Agent (A06)

This initial implementation provides read-only Ask and Plan modes through the shared `ModelGateway`, pinned to `openai/gpt-oss-20b` with fallback disabled. Workspace files are selected by the backend context service and secrets are excluded before model submission.

Edit Mode and the bounded Agent Mode proposal workflow now require approval before file changes. Interactive terminal execution, durable workflow checkpoints, AI-initiated test execution, and corrective loops remain reserved for later Mantis phases. The separate Run action supports only explicit Python/JavaScript file execution with a timeout and bounded output.

