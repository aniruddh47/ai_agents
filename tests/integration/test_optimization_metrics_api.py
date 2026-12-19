from fastapi import status

from backend.core.config import Settings
from backend.main import create_app
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.conversation_context import estimate_tokens
from tests.conftest import authorized_client


def test_optimization_metrics_api_is_authenticated_scoped_and_runtime_only(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    gateway = ModelGateway(MockProvider(), settings=Settings(model_provider="groq"))
    client = authorized_client(create_app(settings=Settings(model_provider="groq"), gateway=gateway))
    workspace_a = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path / "a")}).json()["workspace_id"]
    workspace_b = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path / "b")}).json()["workspace_id"]
    metrics = client.app.state.optimization_metrics
    messages = [{"role": "system", "content": "do not leak this prompt"}, {"role": "user", "content": "private prompt"}]
    metrics.record_model_request(messages, messages, workspace_id=workspace_a, session_id="conversation-a")
    metrics.record_model_request(messages, messages, workspace_id=workspace_a, session_id="conversation-b")
    metrics.record_model_request(messages, messages, workspace_id=workspace_b, session_id="conversation-a")

    response = client.get("/api/v1/development/optimization-metrics", params={"workspace_id": workspace_a, "session_id": "conversation-a"})
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["metrics"]["model_requests"] == 1
    assert body["scope"] == "workspace_session"
    assert body["source"] == "estimated_optimization_metrics"
    assert body["persistence"] == "in_memory_current_backend_process"
    assert body["historical"] is False and body["billable"] is False
    assert "private prompt" not in response.text
    assert "do not leak this prompt" not in response.text

    other_session = client.get("/api/v1/development/optimization-metrics", params={"workspace_id": workspace_a, "session_id": "conversation-c"}).json()
    other_workspace = client.get("/api/v1/development/optimization-metrics", params={"workspace_id": workspace_b, "session_id": "conversation-a"}).json()
    assert other_session["metrics"]["model_requests"] == 0
    assert other_workspace["metrics"]["model_requests"] == 1
    client.app.state.optimization_metrics.reset(workspace_id=workspace_a, session_id="conversation-a")
    reset = client.get("/api/v1/development/optimization-metrics", params={"workspace_id": workspace_a, "session_id": "conversation-a"}).json()
    assert reset["metrics"]["estimated_input_before"] == 0


def test_optimization_metrics_api_rejects_invalid_workspace_and_oversized_session(tmp_path):
    client = authorized_client(create_app(settings=Settings(), gateway=ModelGateway(MockProvider(), settings=Settings(model_provider="groq"))))
    assert client.get("/api/v1/development/optimization-metrics", params={"workspace_id": "unknown"}).status_code == 404
    assert client.get("/api/v1/development/optimization-metrics", params={"session_id": "x" * 129}).status_code == 422
    anonymous = client.app
    from fastapi.testclient import TestClient
    response = TestClient(anonymous).get("/api/v1/development/optimization-metrics")
    assert response.status_code == 401


def test_mock_usage_is_marked_non_billable_and_not_in_optimization_estimate(tmp_path):
    gateway = ModelGateway(MockProvider(), settings=Settings(model_provider="groq"))
    client = authorized_client(create_app(settings=Settings(model_provider="groq"), gateway=gateway))
    spending = client.get("/api/v1/development/spending").json()
    assert spending["active_provider"] == "mock"
    assert spending["active_provider_live"] is False
    assert spending["mock_usage_non_billable"] is True
    assert spending["spending_persistence"] == "persistent_provider_ledger"
    assert estimate_tokens([{ "role": "user", "content": "offline" }]) > 0
