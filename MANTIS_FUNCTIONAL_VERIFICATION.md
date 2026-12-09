# Mantis Functional Verification

Validation date: 2026-12-08  
Branch: `aniruddh`

## Executed checks

| Check | Command / action | Result |
|---|---|---|
| Backend tests | `.venv\Scripts\python.exe -m pytest -q` | PASS — 41 passed, 3 warnings |
| Frontend typecheck | `npm.cmd run typecheck` | PASS |
| Frontend tests | `npm.cmd test` | PASS — 3 tests |
| Frontend build | `npm.cmd run build` | PASS; Vite reports a bundle-size warning |
| Dependency integrity | `.venv\Scripts\python.exe -m pip check` | PASS in prior validation |
| Branch | `git branch --show-current` | PASS — `aniruddh` |
| Web launcher | `scripts/start-mantis.ps1 -NoBrowser -BackendPort 8011 -FrontendPort 5178` | PASS |
| Backend health | `http://127.0.0.1:8011/health` | PASS — `ok` |
| Frontend HTTP | `http://127.0.0.1:5178/` | PASS — 200, React root present |
| Workspace API | POST open `D:\ai_agents` | PASS — 193 files returned |
| Safe cleanup | `scripts/stop-mantis.ps1` | PASS — stopped recorded PIDs only |

## Not claimed as passed

- Native Windows folder picker click-through.
- Browser click-through for create/open/edit/save/rename/delete.
- Real xterm keystrokes, Ctrl+C, resize, reconnect and session close.
- Full browser Git stage/unstage workflow.
- Live GPT-OSS calls from the browser UI during this validation run.
- Playwright end-to-end scenarios; Playwright is not installed in the current
  frontend dependencies.

The latest live synthetic Edit Mode evidence is recorded in
`MANTIS_FULL_AUDIT.md`: GPT-OSS 20B through Groq, one call, 643 total tokens,
approximately 17,961 ms, one validated pending change, and no disk application.

## Port conflict evidence

The default smoke test detected existing listeners on ports 5173 and 8001 and
did not terminate them. The alternate-port run on 5178/8011 passed. This is a
safe, actionable condition, not a hidden cleanup.
