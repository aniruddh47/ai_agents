# Automatic Memory Retrieval

Approved facts in `.mantis/memory.md` are now ranked automatically for each workspace context request. Explicit `@memory` remains supported and returns a bounded newest slice.

Ranking uses lexical token and identifier overlap, framework/database markers, and file order as a local recency proxy. Pending, rejected, deleted, and cross-workspace proposal records are not used because only the approved workspace memory file is eligible. Memory is labelled as lower-priority project context so current user constraints win.
