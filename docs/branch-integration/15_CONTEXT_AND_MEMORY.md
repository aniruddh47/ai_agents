# Context and Memory Integration

## Code context

The index is workspace-keyed and uses WorkspaceService for authorization, ignored paths, Git ignore rules, sensitive-file exclusion, symlink/junction checks and read-size limits. It extracts Python classes/functions/methods and bounded symbols from common JavaScript, TypeScript, Go, Java and Rust-like syntax. Chunks are redacted before context assembly.

ContextService adds only relevant indexed chunks for @workspace or @index references and a task query. It preserves repository-map, current-file, selection, terminal and approved-memory behavior. A mocked request test proves INDEXED CODE reaches the ModelGateway request. Empty index hits return no arbitrary repository chunks.

## Project memory

Approved facts are separate from conversation history. Pending proposals are stored in local metadata, while approved facts are written to workspace .mantis/memory.md. Add, update and remove operations require approval; rejected or deleted facts are not retrieved. Duplicate facts, unresolved updates/removals, secrets and cross-workspace access are rejected.

Model-assisted extraction is provider-independent: it calls the ModelGateway with a structured-output request only when the user explicitly asks to remember/store project information, and creates pending proposals rather than silently changing memory. The provider can be mocked in tests.

Retrieved memory and repository text are marked untrusted context and cannot override system instructions or permission policies.
