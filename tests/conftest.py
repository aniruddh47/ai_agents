import pytest
import os
import shutil
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient

from backend.core.config import ModelCatalog, ModelProfile, Settings, get_settings
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway

os.environ.setdefault("DATABASE_SYNCHRONIZATION", "false")

# Tests must not inherit a developer's ignored repository .env or persistent
# LocalAppData state. Keep the application-level import safe, then narrow each
# test to its own temporary storage below.
_PYTEST_LOCALAPPDATA = Path(tempfile.mkdtemp(prefix="mantis-pytest-localappdata-"))
os.environ["LOCALAPPDATA"] = str(_PYTEST_LOCALAPPDATA)
Settings.model_config["env_file"] = None
get_settings.cache_clear()


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_PYTEST_LOCALAPPDATA, ignore_errors=True)


@pytest.fixture(autouse=True)
def isolate_local_app_data(tmp_path, monkeypatch):
    local_app_data = Path(tempfile.mkdtemp(prefix="mantis-pytest-localappdata-"))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    try:
        yield
    finally:
        shutil.rmtree(local_app_data, ignore_errors=True)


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

