import json

import pytest
from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.main import create_app


def test_api_requires_session_token(mock_gateway):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    assert client.get("/api/v1/agents").status_code == 401
    token = client.get("/api/v1/session", headers={"Origin": "http://127.0.0.1:5173"}).json()["token"]
    assert client.get("/api/v1/agents", headers={"X-Development-Token": token, "Origin": "http://127.0.0.1:5173"}).status_code == 200


def test_session_rejects_null_and_unknown_origins(mock_gateway):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    assert client.get("/api/v1/session").status_code == 200
    assert client.get("/api/v1/session", headers={"Origin": "null"}).status_code == 403
    assert client.get("/api/v1/session", headers={"Origin": "https://evil.invalid"}).status_code == 403


def test_workspace_requires_explicit_trust_without_configured_roots(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    token = client.get("/api/v1/session", headers={"Origin": "http://127.0.0.1:5173"}).json()["token"]
    headers = {"X-Development-Token": token, "Origin": "http://127.0.0.1:5173"}
    denied = client.post("/api/v1/development/workspaces/open", headers=headers, json={"workspace_path": str(tmp_path)})
    assert denied.status_code == 403
    allowed = client.post("/api/v1/development/workspaces/open", headers=headers, json={"workspace_path": str(tmp_path), "trusted": True})
    assert allowed.status_code == 200


@pytest.mark.parametrize("secret", [
    "gsk_abcdefghijklmnop",
    "sk-abcdefghijklmnop",
    "ghp_abcdefghijklmnopqrstuvwxyz",
    "AKIA1234567890ABCDEF",
    "-----BEGIN PRIVATE KEY-----\nsecret\n-----END PRIVATE KEY-----",
])
def test_secret_redaction(secret):
    from backend.core.security import redact_secrets

    assert secret not in redact_secrets(f"value={secret}")


def test_websocket_requires_token_and_accepts_subprotocol(mock_gateway, tmp_path):
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    token = client.get("/api/v1/session", headers={"Origin": "http://127.0.0.1:5173"}).json()["token"]
    with pytest.raises(Exception):
        with client.websocket_connect("/api/v1/development/workspaces/unknown/terminal"):
            pass
    # The workspace is opened through the authenticated HTTP contract.
    workspace = client.post("/api/v1/development/workspaces/open", headers={"X-Development-Token": token, "Origin": "http://127.0.0.1:5173"}, json={"workspace_path": str(tmp_path), "trusted": True}).json()
    with client.websocket_connect(f"/api/v1/development/workspaces/{workspace['workspace_id']}/watch", subprotocols=[token]) as socket:
        assert socket is not None
