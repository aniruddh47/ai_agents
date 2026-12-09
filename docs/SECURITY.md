# Mantis security model

Mantis binds its backend to loopback and creates a fresh random development
session token for every backend process. HTTP API calls must send
`X-Development-Token`; browser WebSockets send the same token as the WebSocket
subprotocol. Token comparisons use constant-time comparison.

Only the exact local Vite/Electron origins are accepted. `null` origins and
unknown origins are rejected, and model endpoints are rate limited in memory.

When `MANTIS_WORKSPACE_ROOTS` is configured, workspaces must resolve beneath one
of those roots. When it is empty, the frontend must obtain explicit workspace
trust before opening a folder. Workspace paths, symlinks, junctions, sensitive
files, and copied directory trees are validated by the backend.

Conversation, diagnostics, and model context text pass through redaction for
Groq keys, OpenAI-style keys, GitHub tokens, AWS access keys, private-key
blocks, and credential-shaped assignments. Secrets must still never be placed
in source files or logs.

Electron uses context isolation, disabled Node integration, sandboxing, a local
Content Security Policy, and opens external HTTP(S) links in the operating
system browser.
