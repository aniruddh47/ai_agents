# Mantis Functional Verification

Validation date: 2026-12-09
Branch: `aniruddh`

## Phase 7 hardening validation

| Check | Result |
|---|---|
| Python version | PASS — Python 3.12.10 |
| Backend tests | PASS — 86 passed, 2 warnings |
| Frontend typecheck | PASS |
| Frontend Vitest | PASS — 10 files, 17 tests |
| Frontend production build | PASS — initial application chunk reduced to about 109 KB; Monaco remains a lazy 3.9 MB vendor chunk |
| `pip check` | PASS — no broken requirements |
| Session-token authentication | PASS — unauthenticated API returns 401; authenticated API succeeds |
| WebSocket token/origin checks | PASS — covered by security tests |
| Workspace trust | PASS — API rejects untrusted workspace opens when roots are unset |
| Secret redaction | PASS — provider keys, GitHub/AWS-shaped keys, private-key blocks, and credential assignments covered |
| CORS | PASS — `null` and unknown origins rejected; exact loopback origins configured |
| Dependency audit | BLOCKED — `pip-audit` is not installed and npm advisory service was unavailable |
| Playwright browser flow | NOT RE-RUN in this validation pass; prior Productivity test body passed but Windows server teardown hung |

## Implemented hardening

- Fresh random backend session token per process.
- `X-Development-Token` on protected HTTP API calls.
- Token subprotocol authentication for browser WebSockets.
- Origin validation for API and WebSocket upgrades.
- In-memory limits on model-calling endpoints.
- Explicit workspace trust when `MANTIS_WORKSPACE_ROOTS` is empty.
- Symlink/junction rejection during workspace operations and directory copy.
- Expanded secret redaction in conversations, diagnostics, context, Edit Mode, and Agent Mode prompts.
- Electron context isolation, disabled Node integration, sandboxing, CSP, backend-served production renderer, and external-link handling.
- GitHub Actions workflow for backend, frontend, build, and Playwright checks.

## Known limitations

- `electron-builder`/Windows installer packaging is not installed or verified in this environment.
- Full Playwright teardown remains unreliable on Windows after a passing test body.
- Monaco is lazy-loaded but its vendor chunk remains large; further worker/language-level splitting is still recommended.
- Dependency vulnerability advisories require a network-enabled audit run.
- The application remains loopback-only and is not intended for remote hosting.

No commits, pushes, merges, or branch changes were made.
