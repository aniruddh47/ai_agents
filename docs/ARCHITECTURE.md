# Mantis architecture

The backend is organized around one stable execution boundary:

```text
VS Code Extension -> Extension Host client -> FastAPI -> AgentRegistry
                                      -> DevelopmentAgent -> AgentLoop
                                      -> ModelGateway -> Anthropic / MockProvider
```

The VS Code extension owns the assistant surface, backend lifecycle, session
authentication and workspace selection. FastAPI owns authorization, context,
indexing, agent execution, approvals, verification, persistence and provider
access. `ModelGateway` owns profile selection, the approved-model allowlist,
retries, fallback policy, JSON parsing, token telemetry and latency measurement.
Agents do not import provider SDKs or call external APIs directly.

Anthropic Haiku, Sonnet and Opus are the production profiles. MockProvider is
used for offline tests and local extension development. Groq remains isolated
as a legacy compatibility adapter because existing provider-contract tests and
explicit legacy configuration still reference it; it is not the Mantis default
and cross-provider fallback remains disabled.

## Phase 1 boundaries

The browser IDE and Electron shell were retired in Phase 1.0.5. The backend
does not serve static frontend files and can start without a `frontend`
directory. The extension Webview is built independently under
`vscode-extension/webview`.

