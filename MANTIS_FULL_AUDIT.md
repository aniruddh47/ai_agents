# Mantis Full Audit

Validation date: 2026-12-08  
Branch: `aniruddh`  
Repository: `D:\ai_agents`

## Result

The browser application is now independently launchable from Electron. The
HTTP/API startup path, workspace registration, file APIs, model gateway path,
approval-based Edit Mode and the existing automated suites are operational.
Mantis is not declared fully functional: native desktop click-through, a real
interactive browser terminal session, and the complete visual workflow still
need manual or Playwright verification.

## Confirmed findings and repairs

| Area | Finding | Repair / current behavior |
|---|---|---|
| Browser startup | Browser refused to open a workspace without Electron | Browser now accepts a local absolute path and calls the same workspace API |
| API origin | Production renderer used a hard-coded backend origin | Browser uses same-origin `/api/v1`; Electron keeps loopback fallback |
| Terminal origin | WebSocket URL was hard-coded for browser use | Browser uses the current origin; Electron keeps loopback fallback |
| Web launch | No root-level one-command browser launcher | Added `scripts/start-mantis.ps1` and exact-PID `stop-mantis.ps1` |
| Port safety | A launcher must not kill unrelated processes | Launcher refuses occupied ports and reports the required alternate-port flags |
| Workspace policy | No configurable browser workspace-root policy | Added `MANTIS_WORKSPACE_ROOTS`, root discovery endpoint, and path enforcement when configured |
| Production web serving | FastAPI did not serve the built web bundle | FastAPI mounts `frontend/mantis/dist` when present |
| API contracts | Frontend lacked copy/move client methods | Added typed API methods; backend routes already use workspace safety checks |

## Functionality matrix

| Feature | Status | Evidence |
|---|---|---|
| FastAPI health | PASS | `GET /health` returned 200 in the alternate-port startup |
| Browser page | PASS | `GET /` returned 200 and contained the React root |
| Workspace open/list | PASS | Opened `D:\ai_agents`; 193 visible files returned |
| Electron shell | PARTIAL | Existing implementation/build validated previously; fresh click-through not automated in this run |
| File CRUD | PARTIAL | Backend tests pass; full browser UI workflow remains untested |
| Monaco editor/tabs/save | PARTIAL | Existing frontend build/typecheck pass; click-through remains untested |
| Search | PARTIAL | Existing backend/API path exists; regex/replace UX is not complete |
| Terminal | PARTIAL | WebSocket service exists; real browser keystroke/session validation remains pending |
| Python/JavaScript run | PASS (backend) | Existing code-runner tests and API path pass; browser click-through pending |
| Git status/diff/stage | PASS (backend) | Existing integration tests pass; visual panel workflow pending |
| Ask/Plan | PASS (backend/live path) | Centralized DevelopmentAgent/ModelGateway path exists; live call evidence is recorded in prior M4 report |
| Edit/approve/reject/undo | PASS (backend) / PARTIAL (browser) | 41 backend tests include change, conflict, checkpoint and undo coverage |
| Agent Mode | BLOCKED BY SCOPE | It remains explicitly pending and does not execute autonomous commands |
| LSP/debugger/problems | NOT IMPLEMENTED | Must not be presented as available |

## Security observations

- API keys remain environment-only and `.env` is ignored.
- Terminal child processes remove common provider-key variables from their environment.
- Workspace-relative filesystem operations reject traversal, links/junctions,
  sensitive names and protected paths.
- Optional configured roots now reject opening outside the allowlist.
- Browser mode is loopback-only by the launcher; production deployments should
  set `MANTIS_WORKSPACE_ROOTS` and add a local-session authorization layer before
  binding beyond loopback.
- The stop script verifies recorded PID, executable path and process start time
  before terminating a process, preventing PID reuse from stopping an unrelated
  process.

## Live model evidence

The previously executed synthetic M4 live proposal used only
`openai/gpt-oss-20b` through Groq: one model call, 240 prompt tokens, 403
completion tokens, 643 total tokens, approximately 17,961 ms latency, and one
validated pending change. No file was applied. The web smoke test did not issue
another live request to conserve free-tier quota.

## Remaining architectural gaps

- Browser native folder selection is impossible without a desktop bridge; the
  browser uses typed paths and the backend owns authorization.
- No Playwright package is currently part of the repository, so full UI E2E was
  not claimed from HTTP smoke tests.
- Terminal resize/reconnect/session management is not yet a complete multi-session
  terminal product.
- Full global search/replace, external-modification watchers, language servers,
  debugger integration and autonomous Agent Mode remain future work.
