# Testing and Quality Analysis

## Test organization

Backend tests cover configuration, schemas, security/workspace policy, base agent, gateway/providers, context, code execution, Git, LSP, history/diagnostics, checkpoints, task/run stores, agent commands and the bounded agent loop. Integration tests cover the API, development API, IDE workflow, phase 6 productivity endpoints and phase 11 recovery/isolation flows. Evals contain scenario data and a runner.

Frontend tests cover utilities, Zustand state, Markdown, productivity, terminal tabs, assistant panel, runtime status, i18n, branding, LSP and color checks. Playwright specs cover browser functional flows, assistant/agent flows and visual capture/server setup.

## Historical results

Existing reports record historical backend, frontend typecheck/build, synthetic edit/agent and live-smoke results. They are documentation evidence only. This audit did not execute tests, builds, npm, pip or live Groq calls, so no result here should be interpreted as current passing status.

## Important missing tests

- Full Electron launch and native folder picker under current branch.
- Extension host/Webview message contract and multi-window lifecycle.
- Worker failure that leaves durable row/state/UI status inconsistent.
- Groq rate-limit exhaustion with user-visible retry/terminal state.
- Dirty VS Code document and document-version conflict during native apply.
- Native diagnostics/Git/terminal permissions.
- Large repository context budget and secret filtering at scale.
- Complete autonomous test/build/self-correction loop.

