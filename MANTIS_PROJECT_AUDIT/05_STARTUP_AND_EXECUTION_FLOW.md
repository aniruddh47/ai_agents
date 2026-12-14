# Startup and Execution Flow

## Documented startup commands

The repository documents these commands but they were not executed during this audit:

```powershell
cd D:\ai_agents
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8001
```

The Mantis launcher is `scripts/start-mantis.ps1`; the project also contains the user-added wrapper `start-mantis.bat`. The PowerShell launcher starts FastAPI and Vite, waits for backend health, records owned process IDs and optionally opens the browser. `scripts/stop-mantis.ps1` stops only the recorded session.

## Startup sequence from source inspection

```mermaid
sequenceDiagram
  participant L as start-mantis.ps1
  participant B as Uvicorn / backend.main:app
  participant F as Vite renderer
  participant H as /health
  participant U as Browser/Electron
  L->>B: start loopback FastAPI on backend port (default 8001)
  B->>B: create Settings, ModelCatalog, services, registry and supervisor
  B->>B: generate process session token and configure CORS
  L->>F: start Vite on frontend port (default 5173)
  L->>H: poll health until successful or timeout
  H-->>L: status ok / environment / provider
  L->>U: open browser when enabled
```

## Environment variables by name

`APP_ENV`, `MODEL_PROVIDER`, `GROQ_API_KEY`, `DEFAULT_MODEL_PROFILE`, `ALLOW_PAID_MODELS`, `MODEL_TIMEOUT`, `MODEL_MAX_RETRIES`, `DEVELOPMENT_API_TOKEN`, `MANTIS_WORKSPACE_ROOTS`, `MANTIS_ALLOWED_ORIGINS`, `VITE_BACKEND_URL`, and worker/run database path variables are referenced by source/config. Values were not read into the audit.

## Ports and modes

| Mode | Backend | Frontend | Notes |
|---|---:|---:|---|
| Direct backend | 8001 by documented example | none | `uvicorn backend.main:app` |
| Browser development | 8001 | 5173 | PowerShell launcher; Vite proxy or `VITE_BACKEND_URL` |
| Alternate development | configurable | configurable | launcher accepts `-BackendPort`/`-FrontendPort` |
| Electron | 8001 | built renderer or dev renderer | Electron starts/uses local app; native folder picker via preload |
| Production packaging | not fully evidenced | Vite/Electron build configs exist | packaging/distribution requires further runtime verification |

## Shutdown and recovery

FastAPI shutdown calls the agent supervisor shutdown path. The launcher records process ownership and stop script terminates only that session. `AgentWorkerSupervisor.recover()` requeues persisted `running`/provider-waiting runs after backend restart, while the monitor requeues stale heartbeat runs. This is durable-run recovery, not a complete semantic resume guarantee; provider failures and stale status reconciliation need explicit testing.

## Failure scenarios

- PowerShell execution policy can prevent the launcher unless invoked with an approved bypass.
- An occupied port causes safe launcher failure; no process should be killed implicitly.
- Missing/invalid provider key affects model health and model calls, not `/health`.
- Groq 429/rate limits are normalized by the gateway but may leave a user-visible run waiting/failing depending on worker persistence state.
- Closing the supervisor/launcher window can terminate owned services; a detached launcher is not evidenced as a supported lifecycle.
