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

The default managed mode is offline test mode. It starts the existing backend
with live Anthropic/Groq calls disabled and `MANTIS_WORKER_PROVIDER=mock`.
The extension never receives provider credentials.
