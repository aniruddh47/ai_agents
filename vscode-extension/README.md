# Mantis VS Code Extension

This package connects VS Code to the existing Mantis FastAPI backend. It does
not duplicate the AgentLoop or provider logic.

## F5 development

1. Open `D:\ai_agents\vscode-extension` in VS Code.
2. Run `npm.cmd install` once.
3. Press `F5`.
4. Open the Mantis icon in the Activity Bar.

Managed backend startup derives the repository directory from the extension
location and uses `.venv\Scripts\python.exe` by default. Set
`mantis.backend.installationDirectory` and `mantis.backend.pythonPath` when the
backend is installed elsewhere.

## Local VSIX installation

Build a local package from this directory:

```powershell
npm.cmd ci
npm.cmd run package:vsix
code.cmd --install-extension ..\artifacts\mantis-0.2.1.vsix
```

The VSIX contains the extension host and Webview bundles, but not Python or the
FastAPI backend. For a managed backend, configure the trusted machine settings
`mantis.backend.installationDirectory` (for example `D:\ai_agents`) and,
when needed, `mantis.backend.pythonPath` (for example
`D:\ai_agents\.venv\Scripts\python.exe`). These settings are deliberately
machine-scoped so an untrusted workspace cannot select the executable.

Use `mantis.backend.mode = existing` only when connecting to an explicitly
running, compatible local backend. Existing-backend mode does not claim process
ownership or stop that server. New installations default to managed offline
MockProvider mode; no Claude or Groq request is made by the extension’s test
workflow.

The default managed mode is offline test mode. It starts the existing backend
with live Anthropic/Groq calls disabled and `MANTIS_WORKER_PROVIDER=mock`.
The extension never receives provider credentials.
