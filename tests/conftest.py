import pytest
import os
from fastapi.testclient import TestClient

from backend.core.config import ModelCatalog, ModelProfile, Settings
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway

os.environ.setdefault("DATABASE_SYNCHRONIZATION", "false")


class AuthorizedTestClient(TestClient):
    def request(self, method, url, **kwargs):
        payload = kwargs.get("json")
        if isinstance(payload, dict) and "workspace_path" in payload:
            kwargs["json"] = {**payload, "trusted": True}
        return super().request(method, url, **kwargs)


def authorized_client(app) -> TestClient:
    return AuthorizedTestClient(
        app,
        headers={
            "Origin": "http://127.0.0.1:5173",
            "X-Development-Token": app.state.session_token,
        },
    )


@pytest.fixture
def settings() -> Settings:
    return Settings(model_max_retries=0)


@pytest.fixture
def catalog() -> ModelCatalog:
    qwen = "qwen/qwen3.8-27b"
    oss = "openai/gpt-oss-20b"
    return ModelCatalog(
        approved_models=[qwen, oss],
        profiles={
            "general": ModelProfile(name="general", model_id=qwen, purpose="general"),
            "coding": ModelProfile(name="coding", model_id=qwen, purpose="coding"),
            "reasoning": ModelProfile(name="reasoning", model_id=oss, purpose="reasoning"),
            "planning": ModelProfile(name="planning", model_id=oss, purpose="planning"),
        },
    )


@pytest.fixture
def mock_gateway(settings, catalog):
    return ModelGateway(MockProvider(), settings=settings, catalog=catalog)

