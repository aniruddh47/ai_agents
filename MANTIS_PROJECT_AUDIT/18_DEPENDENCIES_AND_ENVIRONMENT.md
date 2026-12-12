# Dependencies and Environment

## Declared Python dependencies

`requirements.txt` pins FastAPI 0.115.6, Uvicorn 0.34.0, Pydantic 2.10.5, pydantic-settings 2.7.1, PyYAML 6.0.2, LiteLLM 1.59.8, LangGraph 0.2.60, pytest 8.3.4, pytest-asyncio 0.25.2, httpx 0.27.2, Windows `pywinpty` 2.0.15 and watchfiles 1.3.0.

## JavaScript dependencies

`frontend/mantis/package.json`/lockfile define the React/Vite renderer, TypeScript, Zustand, Monaco, xterm, Lucide icons, Electron, Playwright and Vitest/tooling stack. The lockfile is the source for exact resolved versions; this audit does not install or upgrade packages.

## Version/reuse assessment

| Dependency | Role | VS Code extension need |
|---|---|---|
| FastAPI/Uvicorn | local backend HTTP/WebSocket | Keep if using local backend |
| Pydantic | API/agent contracts | Keep server-side |
| LiteLLM | provider abstraction | Keep server-side |
| LangGraph | bounded agent workflows | Keep server-side |
| React/TypeScript | Webview UI candidate | Reuse with Webview adapter |
| Monaco | current browser editor | Replace with VS Code editor APIs |
| Electron | desktop shell | Remove from extension package |
| Zustand | UI state | Reuse selectively in Webview |
| xterm | terminal renderer | Prefer VS Code terminal integration; retain only for custom output view |
| Playwright/Vitest | browser tests | Keep for renderer; add VS Code integration tests |

## Environment warnings

`.env` exists and is sensitive. It was not read. The application expects a Groq key for live calls; tests inject a mock provider. The repository contains multiple Python environment directories, so launcher selection of `.venv` is important.
