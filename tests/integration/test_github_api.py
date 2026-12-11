from unittest import TestCase

from fastapi.testclient import TestClient

from backend.main import create_app


class GitHubStub:
    def account(self):
        return {"configured": False, "connected": False, "username": ""}


class GitHubRouteTests(TestCase):
    def make_client(self, app_env="development", token=None):
        app = create_app(app_env=app_env, development_api_token=token)
        app.state.github = GitHubStub()
        return TestClient(app, headers={"X-Development-Token": app.state.session_token})

    def test_account_endpoint_is_registered(self):
        response = self.make_client().get("/api/v1/github/account")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["connected"])

    def test_write_operations_require_confirmation(self):
        response = self.make_client().post("/api/v1/github/repositories", json={"name": "demo"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Confirm", response.json()["detail"])

    def test_non_development_requests_require_access_token(self):
        client = self.make_client("production", "test-development-token")
        client.headers.pop("X-Development-Token", None)
        self.assertEqual(client.get("/api/v1/github/account").status_code, 401)
        response = client.get(
            "/api/v1/github/account",
            headers={"X-Development-Token": client.app.state.session_token},
        )
        self.assertEqual(response.status_code, 200)

    def test_oauth_callback_reaches_state_validation_without_session_header(self):
        response = self.make_client().get("/api/v1/github/oauth/callback?code=sample&state=invalid")
        self.assertEqual(response.status_code, 400)
        self.assertIn("OAuth state", response.json()["detail"])

    def test_legacy_oauth_callback_path_reaches_state_validation_without_session_header(self):
        response = self.make_client().get("/api/github/oauth/callback?code=sample&state=invalid")
        self.assertEqual(response.status_code, 400)
        self.assertIn("OAuth state", response.json()["detail"])
