# Setup

## Python environment

Install Python 3.12.x, then from the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env` only when local configuration is required. Keep
provider keys in the environment; they are never returned by the API or sent
to the extension Webview. For zero-cost development use
`MANTIS_OFFLINE_MODE=1` and the MockProvider.

## Run

```powershell
uvicorn backend.main:app --host 127.0.0.1 --port 8001
```

The health endpoint is `GET /health`. Model profiles and registered agents are available at `/api/v1/models` and `/api/v1/agents`. `/api/v1/models/test` is a development-only connectivity probe, not a general inference endpoint.

## Tests

```powershell
pytest -q
```

Tests inject `MockProvider`; no API key or network access is required.

## VS Code extension

```powershell
cd vscode-extension
npm ci
npm run typecheck
npm test
npm run build
```

Open `vscode-extension` in VS Code and press F5. Managed mode starts the
trusted backend from the repository environment, while existing mode connects
only to the configured loopback URL. The extension registers and authorizes
the current VS Code workspace before enabling chat.

