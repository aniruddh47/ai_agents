# AI Agent

Phase 1 establishes a reusable FastAPI/Pydantic framework for 11 independently developed agents. It currently includes one offline-testable sample agent, a centralized LiteLLM/Groq gateway, approved model profiles, mock-provider support, API health/registry/model endpoints, and scaffolds for the 11 production agents.

See [docs/SETUP.md](docs/SETUP.md) to install and run the backend, [docs/AGENT_CONTRACT.md](docs/AGENT_CONTRACT.md) for the developer contract, [docs/SECURITY.md](docs/SECURITY.md) for the local security model, and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for boundaries and Phase 1 scope.

The Phase 1 Mantis development workspace lives in [frontend/mantis](frontend/mantis). Its implementation and contributor boundaries are documented in [docs/mantis/ARCHITECTURE.md](docs/mantis/ARCHITECTURE.md) and [docs/mantis/DEVELOPMENT.md](docs/mantis/DEVELOPMENT.md).

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8001
```

For the complete browser IDE, run `.\scripts\start-mantis.ps1`. The backend
generates a fresh local session token at startup. When `MANTIS_WORKSPACE_ROOTS`
is empty, Mantis requires explicit workspace trust before opening a folder.
See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) and
[docs/KEYBOARD_SHORTCUTS.md](docs/KEYBOARD_SHORTCUTS.md) for operational help.
