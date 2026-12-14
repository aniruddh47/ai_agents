# Mantis troubleshooting

## Backend authentication errors

Restart the backend and reload the page. The session token is generated per
backend process and is held in renderer memory (or supplied through the
Electron preload bridge). Do not copy it into `.env` or source code.

## Port already in use

Inspect the listener before stopping anything:

```powershell
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 5173,8001
```

Use `scripts/start-mantis.ps1 -BackendPort 8011 -FrontendPort 5178` for an
alternate pair. Stop only a session recorded by `scripts/stop-mantis.ps1`.

## Workspace rejected

Set `trusted: true` only through the application flow after confirming the
folder. For a deployment allowlist, set `MANTIS_WORKSPACE_ROOTS` to
semicolon-separated absolute roots.

## Dependency audits

`pip check` is offline. `pip-audit` and `npm audit` require their package
indexes; their current availability is recorded in
`docs/DEPENDENCY_AUDIT.md`.
