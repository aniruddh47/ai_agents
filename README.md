# Mantis

Mantis is a local AI development agent delivered through a VS Code extension.
The extension owns the user interface and connects to the existing FastAPI
backend, which owns workspace authorization, indexing, context retrieval,
conversation state, approvals, tools, verification and provider access.

The retired browser IDE and Electron shell are no longer part of the product.
Historical browser/Electron material is retained under `docs/archive` where it
is useful for recovery or design history.

See [docs/SETUP.md](docs/SETUP.md), [docs/SECURITY.md](docs/SECURITY.md),
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and
[vscode-extension/README.md](vscode-extension/README.md) for the detailed
contracts and development workflow.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8001
```

## VS Code extension

```powershell
cd vscode-extension
npm ci
npm run typecheck
npm test
npm run build
```

Open `D:\ai_agents\vscode-extension` in VS Code and press F5. The extension
starts or discovers a trusted loopback backend, authenticates through the
backend session endpoint, registers the current VS Code workspace and exposes
Ask/Plan chat through the React Webview. Managed mode uses the repository
`.venv` by default; existing mode can connect to an explicitly configured
local backend URL. Backend lifecycle ownership, recovery and diagnostics are
handled by the extension host, not the Webview.

For zero-cost development set `MANTIS_OFFLINE_MODE=1` and use the MockProvider.
Production Claude configuration remains backend-only and must stay in local
environment configuration; credentials are never sent to the extension
Webview. Workspace Trust and the backend workspace allowlist still apply.

The backend-only launcher is available for diagnostics and existing-mode tests:
`.\scripts\start-mantis.ps1`. It does not start a frontend.
The backend generates a fresh local session token at startup. When
`MANTIS_WORKSPACE_ROOTS` is empty, Mantis requires explicit workspace trust
before opening a folder. See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)
for operational help.
