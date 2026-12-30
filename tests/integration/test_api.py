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


def test_backend_startup_logs_configured_agent_execution_engine(mock_gateway, caplog):
    caplog.set_level("INFO", logger="backend.main")
    settings = Settings(agent_execution_engine="agent_loop")
    with TestClient(create_app(settings=settings, gateway=mock_gateway)):
        pass
    assert "Mantis backend startup" in caplog.text
    assert "agent execution engine=agent_loop" in caplog.text


def test_backend_health_reports_configured_agent_execution_engine(mock_gateway):
    settings = Settings(agent_execution_engine="agent_loop")
    with TestClient(create_app(settings=settings, gateway=mock_gateway)) as client:
        assert client.get("/health").json()["agent_execution_engine"] == "agent_loop"
        assert client.get("/api/v1/development/health").json()["agent_execution_engine"] == "agent_loop"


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

