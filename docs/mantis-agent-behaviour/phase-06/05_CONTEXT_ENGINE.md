# Context Engine

Context assembly now records source attribution, selected files, memory count, estimated character size, and truncation. It accepts active-file content when explicitly supplied, selection, terminal output, project rules, repository maps, explicit files, and relevant indexed chunks.

Indexed chunks are retrieved for a task query without requiring `@workspace`; repository-wide content is still bounded and deduplicated by content. The configurable `MANTIS_CONTEXT_MAX_CHARS` limit protects the model request. Missing indexing falls back to existing bounded workspace search.
