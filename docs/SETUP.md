# Setup

## Python environment

Install Python 3.12.x, then from the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env` and set `GROQ_API_KEY` only for an authorized development machine. The key is never returned by the API or written to logs.

## Run

```powershell
uvicorn backend.main:app --reload
```

The health endpoint is `GET /health`. Model profiles and registered agents are available at `/api/v1/models` and `/api/v1/agents`. `/api/v1/models/test` is a development-only connectivity probe, not a general inference endpoint.

## Tests

```powershell
pytest -q
```

Tests inject `MockProvider`; no API key or network access is required.

## Future Ollama integration

Add a provider implementing `BaseProvider` behind `ModelGateway`, preserve the approved-model policy, and add explicit configuration/tests. Do not download models or enable local inference in Phase 1.

