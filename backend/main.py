"""Small FastAPI application exposing only the GitHub integration API."""

from __future__ import annotations

import os
from types import SimpleNamespace

from dotenv import load_dotenv
from fastapi import FastAPI

from backend.api.github import router as github_router
from backend.integrations.github import GitHubIntegration

load_dotenv()


def create_app(*, app_env: str | None = None, development_api_token: str | None = None) -> FastAPI:
    app = FastAPI(title="GitHub Integration API", version="0.1.0")
    app.state.settings = SimpleNamespace(
        app_env=(app_env or os.getenv("APP_ENV", "development")).casefold(),
        development_api_token=(development_api_token if development_api_token is not None else os.getenv("DEVELOPMENT_API_TOKEN", "")),
    )
    app.state.github = GitHubIntegration()
    app.include_router(github_router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
