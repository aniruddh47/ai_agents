import pytest

from backend.core.config import ModelCatalog, ModelProfile, Settings
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway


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

