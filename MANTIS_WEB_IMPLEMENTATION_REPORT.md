# Mantis Web Implementation Report

## Implemented

- Browser-first startup path with `scripts/start-mantis.ps1`.
- Exact-process cleanup with `scripts/stop-mantis.ps1`.
- Same-origin browser API calls and WebSocket construction.
- Browser workspace opening through backend-validated local absolute paths.
- Configurable `MANTIS_WORKSPACE_ROOTS` policy and discovery endpoint.
- Optional FastAPI serving of the built Mantis web bundle.
- Typed frontend copy/move API methods.
- Workspace policy regression tests.

## Architecture decision

Electron is now an optional desktop shell. Core Mantis functionality is served
by FastAPI plus the React/Vite application. The browser cannot access a native
Windows directory picker directly, so it submits a typed path to the loopback
backend. The backend, not the browser, resolves and validates the path.

## Verification summary

The alternate-port browser startup passed HTTP health, frontend loading and
workspace opening. The existing backend and frontend automated suites pass.
The default ports remain occupied by pre-existing processes, and the launcher
intentionally refuses to kill them.

## Limitations

This report does not claim complete IDE parity with VS Code. Browser UI
click-through, terminal interaction, native picker interaction, Playwright E2E,
LSP/debugger support and autonomous Agent Mode are still pending or out of
scope. GPT-OSS 20B remains the only Mantis model and no fallback provider is
introduced.

## Run

```powershell
.\scripts\start-mantis.ps1
```

If 8001/5173 are occupied by another process, inspect it and use a free pair:

```powershell
.\scripts\start-mantis.ps1 -BackendPort 8011 -FrontendPort 5178
```
