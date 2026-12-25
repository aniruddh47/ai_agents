# Mantis troubleshooting

## Backend authentication errors

Restart the backend and use `Mantis: Retry Connection` in VS Code. The session
token is generated per backend process and held by the extension host. Do not
copy it into `.env`, the Webview or source code.

## Port already in use

Inspect the listener before stopping anything:

```powershell
Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 8001
```

Use `scripts/start-mantis.ps1 -BackendPort 8011` for an alternate backend
port. Stop only a session recorded by `scripts/stop-mantis.ps1`. In VS Code,
use the managed backend settings or `Mantis: Restart Managed Backend`.

## Workspace rejected

Set `trusted: true` only through the application flow after confirming the
folder. For a deployment allowlist, set `MANTIS_WORKSPACE_ROOTS` to
semicolon-separated absolute roots.

## Dependency audits

`pip check` is offline. `pip-audit` and `npm audit` require their package
indexes; their current availability is recorded in
`docs/DEPENDENCY_AUDIT.md`.
