# Context and Code Understanding

## Present implementation

ContextService and WorkspaceService provide bounded context from an authorized workspace. The assistant can receive current_file, selection, context_refs, terminal_output and prior_messages through request schemas. The repository tool layer can list files, read files, search code, inspect repository metadata and inspect dependencies.

Sensitive and high-risk content is filtered: environment files, key/certificate/private-key patterns, ignored directories, binary files and oversized files are not suitable assistant context. Secrets are redacted before persisted or sent to the provider.

## Not found in source inspection

No embedding/vector database/RAG pipeline, Tree-sitter symbol index, incremental project index, semantic ranking engine, language-server reference graph or durable dependency graph was evidenced. Text search and explicit references are the primary discovery mechanisms. Git status/diff and diagnostics surfaces exist, but they are not consistently included in all LLM context paths.

## Context lifecycle

1. Request schema accepts active file/selection/reference and optional terminal/prior messages.
2. Workspace/path policy validates references.
3. ContextService reads permitted bounded content.
4. Redaction and size limits are applied.
5. Intent/mode workflow constructs the model messages.
6. ModelGateway sends only the resulting messages and structured options.

## Large repository limitation

For hundreds or thousands of files, full scanning and unranked text search will consume time/tokens and miss semantic relationships. A VS Code integration should pass active editor context first, use workspace symbol/definition/reference APIs, rank files by imports/Git/diagnostics/task references, compact older conversation, and enforce per-source budgets. Sensitive-file filtering must remain server-side even when the extension supplies unsaved buffers.

