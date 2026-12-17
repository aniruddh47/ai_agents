# Error and Recovery Handling

| Scenario | Existing handling/evidence | Gap or recommendation | Priority |
|---|---|---|---|
| Invalid/missing credentials | provider errors normalized; model health route exposes failure | clear user remediation and avoid repeated health calls | Medium |
| Groq 429/rate limit | provider category and gateway retry/fallback policy | quota-aware backoff, next retry time and terminal UI state | High |
| timeout | model timeout category; code runner/terminal limits | consistent cancellation across worker and UI | High |
| 400/401/403/500 | HTTP/provider mapping and generic API error payloads | preserve safe category plus actionable detail | Medium |
| invalid JSON/model output | structured response parsing and validation | record raw-safe response diagnostics and retry budget | High |
| file missing/permission/traversal | WorkspaceService policy and framework errors | native document/path reconciliation | High |
| concurrent modification | hashes/checkpoints and stale/conflict status | use VS Code document versions | High |
| unsaved changes | unsaved_paths/content payloads and refusal | extension must supply in-memory buffers | High |
| terminal failure | WebSocket disconnect handling and bounded process | reconnect/terminal ownership UI | Medium |
| command/test failure | execution result status and output | agent test/repair loop is incomplete | High |
| database failure | SQLite fallback paths and locks | surface persistence failure rather than silently continue | High |
| backend crash/restart | supervisor requeue/heartbeat, RunStore persistence | reconcile worker failure and semantic resume | High |
| frontend crash | browser reload can re-fetch runs/conversations | extension state restoration and event replay | Medium |
| infinite loop | budgets/repeated failure limits | explicit per-tool idempotency/terminal criteria | High |
| user cancellation | cancel endpoints and worker stop | in-flight model call cancellation and atomic state | High |

Historical test reports contain positive results, but they are not current runtime verification because this audit intentionally did not execute tests or startup.

