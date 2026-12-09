from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.main import create_app
from backend.providers.model_gateway import ModelGateway
from tests.conftest import authorized_client

TestClient = authorized_client


def test_health_models_and_agents_endpoints(mock_gateway):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    assert client.get("/health").json()["status"] == "ok"
    assert len(client.get("/api/v1/models").json()["profiles"]) == 4
    agents = client.get("/api/v1/agents").json()["agents"]
    assert len(agents) == 12
    assert {agent["status"] for agent in agents} == {"implemented", "planned"}


def test_model_test_endpoint_uses_mock_provider(mock_gateway):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    response = client.post("/api/v1/models/test", json={"profile": "coding", "prompt": "test"})
    assert response.status_code == 200
    assert response.json()["model_used"] == "qwen/qwen3.8-27b"


def test_model_test_endpoint_is_protected_outside_development(mock_gateway):
    settings = Settings(app_env="production", development_api_token="secret")
    client = TestClient(create_app(settings=settings, gateway=mock_gateway))
    response = client.post("/api/v1/models/test", headers={"X-Development-Token": "wrong"}, json={"prompt": "test"})
    assert response.status_code == 401
    response = client.post(
        "/api/v1/models/test",
        headers={"X-Development-Token": client.app.state.session_token},
        json={"prompt": "test"},
    )
    assert response.status_code == 200


def test_model_test_endpoint_rejects_unknown_profile(mock_gateway):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    response = client.post("/api/v1/models/test", json={"profile": "not-approved", "prompt": "test"})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "configuration_error"

