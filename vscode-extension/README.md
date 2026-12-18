# Mantis VS Code Extension

This package connects VS Code to the existing Mantis FastAPI backend. It does
not duplicate the AgentLoop or provider logic.

The Assistant view includes Ask and Plan conversations, selected-code context,
and approval based Edit proposals. The Workspace tab lists indexed files and
opens them in VS Code; its shortcuts use VS Code Explorer, Search, Source
Control, and Terminal. The GitHub tab supports OAuth connection, repository
selection, open issues and pull requests, and creating issues or pull requests.
GitHub OAuth opens a backend redirect in the system browser so the OAuth state
cookie is set in the browser that receives the callback.

The browser IDE has additional Mantis-specific panels and workflows that are
not part of this VS Code extension view. VS Code continues to provide its own
editor, terminal, and source control interfaces.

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
