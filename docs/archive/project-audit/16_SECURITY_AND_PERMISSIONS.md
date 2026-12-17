# Security and Permissions

## Existing controls

- Backend binds to loopback for local use.
- A fresh development session token is generated per backend process; comparison is constant-time.
- CORS/origin checks reject unexpected origins and WebSocket token protocols protect socket routes.
- Workspace trust/root allowlists, resolved-path checks, traversal prevention and linked path/junction validation constrain file access.
- Sensitive files include environment files, SSH/private keys and credential-like content; redaction covers common Groq/OpenAI/GitHub/AWS/private-key patterns.
- File size, binary and encoding limits reduce accidental context exfiltration.
- Electron uses context isolation, sandboxing, disabled Node integration, narrow preload exposure and a local CSP.
- AI system prompts treat repository text and tool output as untrusted and warn about prompt injection.
- User terminal is separate from the AI workflow; mutating edits require approval.

## Gaps for a company-internal extension

Add VS Code workspace trust integration, explicit per-tool permission scopes, native confirmation for terminal/Git/network operations, extension-host secret storage, backend process ownership per window, secure random session handoff, origin/port binding restrictions, audit events for approvals, rate limiting shared across workers and dependency/SBOM review. Do not expose GROQ_API_KEY to the Webview or extension renderer.

This is a defensive static review only. No exploitation or bypass testing was attempted.

