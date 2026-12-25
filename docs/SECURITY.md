# Mantis security model

Mantis binds its backend to loopback and creates a fresh random development
session token for every backend process. HTTP API calls must send
`X-Development-Token`; browser WebSockets send the same token as the WebSocket
subprotocol. Token comparisons use constant-time comparison.

The retained backend is loopback-only. The VS Code extension communicates
through the extension host's validated native HTTP transport; it does not
depend on browser or Electron origins. Unknown origins remain rejected where
the API receives an Origin header, and model endpoints are rate limited in
memory.

When `MANTIS_WORKSPACE_ROOTS` is configured, workspaces must resolve beneath one
of those roots. When it is empty, the VS Code extension must obtain explicit workspace
trust before opening a folder. Workspace paths, symlinks, junctions, sensitive
files, and copied directory trees are validated by the backend.

Conversation, diagnostics, and model context text pass through redaction for
Groq keys, OpenAI-style keys, GitHub tokens, AWS access keys, private-key
blocks, and credential-shaped assignments. Secrets must still never be placed
in source files or logs.

The extension keeps backend credentials and session tokens in the extension
host. Tokens are not passed to Webview JavaScript; the Webview receives only
typed, sanitized state and response data under a restrictive Content Security
Policy.
