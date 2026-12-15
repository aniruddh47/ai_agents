import tempfile
import json
from types import SimpleNamespace
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase

from fastapi.testclient import TestClient

from backend.core.schemas import TokenUsage
from backend.main import create_app
from backend.services.agent_loop import AgentLoop
from backend.services.extension_service import ExtensionError, ExtensionService
from backend.services.workspace_service import WorkspaceService


class ExtensionServiceTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "extensions.sqlite3"
        self.service = ExtensionService(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def test_catalog_has_all_requested_first_party_entries_and_searches(self):
        catalog = self.service.catalog("profile-one")
        self.assertEqual(len(catalog), 56)
        self.assertGreaterEqual(len(self.service.catalog("profile-one", query="python")), 1)
        self.assertEqual(len(self.service.catalog("profile-one", category="GitHub")), 6)

    def test_install_enable_configuration_and_persistence_are_profile_scoped(self):
        installed = self.service.install("profile-one", "json-formatter")
        self.assertTrue(installed["installed"])
        self.assertTrue(installed["enabled"])
        self.service.set_enabled("profile-one", "json-formatter", False)
        self.assertFalse(self.service.details("profile-one", "json-formatter")["enabled"])
        self.assertFalse(self.service.details("profile-two", "json-formatter")["installed"])
        reopened = ExtensionService(self.db)
        self.assertFalse(reopened.details("profile-one", "json-formatter")["enabled"])
        self.assertFalse(reopened.details("profile-two", "json-formatter")["installed"])
        reopened.install("profile-one", "rest-api-tester")
        configured = reopened.configure("profile-one", "rest-api-tester", {"base_url": "https://api.example.test"})
        self.assertEqual(configured["configuration_values"]["base_url"], "https://api.example.test")

    def test_workspace_install_does_not_leak_between_paths(self):
        self.service.install("profile-one", "python-support", "workspace", r"C:\projects\alpha")
        self.assertTrue(self.service.details("profile-one", "python-support", "workspace", r"C:\projects\alpha")["installed"])
        self.assertFalse(self.service.details("profile-one", "python-support", "workspace", r"C:\projects\beta")["installed"])
        self.assertFalse(self.service.details("profile-two", "python-support", "workspace", r"C:\projects\alpha")["installed"])

    def test_workspace_catalog_marks_user_install_as_inherited_until_override(self):
        self.service.install("profile-one", "python-support")
        inherited = self.service.details("profile-one", "python-support", "workspace", r"C:\projects\alpha")
        self.assertTrue(inherited["inherited"])
        self.assertEqual(inherited["scope"], "user")
        self.service.install("profile-one", "python-support", "workspace", r"C:\projects\alpha")
        overridden = self.service.details("profile-one", "python-support", "workspace", r"C:\projects\alpha")
        self.assertFalse(overridden["inherited"])
        self.assertEqual(overridden["scope"], "workspace")

    def test_update_and_enabled_agent_tool_discovery(self):
        self.service.install("profile-one", "ai-code-reviewer")
        with self.service._connection() as connection:
            connection.execute("UPDATE extension_installations SET version='0.9.0' WHERE profile_id='profile-one' AND extension_id='ai-code-reviewer'")
        self.assertTrue(self.service.details("profile-one", "ai-code-reviewer")["has_update"])
        self.service.update("profile-one", "ai-code-reviewer")
        self.assertFalse(self.service.details("profile-one", "ai-code-reviewer")["has_update"])
        self.assertIn("ai-code-reviewer", [item["id"] for item in self.service.agent_tools("profile-one")])
        self.service.install("profile-one", "multi-agent-orchestrator")
        self.assertIn("multi-agent-orchestrator", [item["id"] for item in self.service.agent_tools("profile-one")])
        self.service.set_enabled("profile-one", "multi-agent-orchestrator", False)
        self.assertNotIn("multi-agent-orchestrator", [item["id"] for item in self.service.agent_tools("profile-one")])
        self.service.set_enabled("profile-one", "ai-code-reviewer", False)
        self.assertNotIn("ai-code-reviewer", [item["id"] for item in self.service.agent_tools("profile-one")])

    async def test_json_formatter_is_a_real_enabled_capability(self):
        self.service.install("profile-one", "json-formatter")
        response = await self.service.execute("profile-one", "json-formatter", {"content": '{"a":1}'})
        self.assertEqual(response["result"], '{\n  "a": 1\n}\n')
        self.assertEqual(self.service.logs("profile-one", "json-formatter")[0]["status"], "success")
        with self.assertRaisesRegex(ExtensionError, "Invalid JSON"):
            await self.service.execute("profile-one", "json-formatter", {"content": "{"})
        self.assertEqual(self.service.logs("profile-one", "json-formatter")[0]["status"], "error")
        self.service.set_enabled("profile-one", "json-formatter", False)
        with self.assertRaisesRegex(ExtensionError, "enabled"):
            await self.service.execute("profile-one", "json-formatter", {"content": "{}"})

    async def test_ai_extension_uses_the_configured_model_gateway(self):
        class Gateway:
            async def complete(self, messages, **kwargs):
                self.messages = messages
                return SimpleNamespace(content="One concrete review finding.", model_used="configured-model")

        gateway = Gateway()
        self.service.install("profile-one", "ai-code-reviewer")
        result = await self.service.execute("profile-one", "ai-code-reviewer", {"content": "token = 'gsk_abcdefghijklmnopqrstuvwxyz'"}, gateway=gateway)
        self.assertEqual(result["result"], "One concrete review finding.")
        self.assertEqual(result["model"], "configured-model")
        self.assertNotIn("gsk_", gateway.messages[-1]["content"])

    def test_database_credentials_are_not_persisted_as_plaintext(self):
        self.service.install("profile-one", "mongodb-explorer")
        with self.assertRaisesRegex(ExtensionError, "Credential-bearing"):
            self.service.configure("profile-one", "mongodb-explorer", {"uri": "mongodb+srv://user:password@cluster.example/db"})

    async def test_rest_tester_blocks_private_network_targets(self):
        self.service.install("profile-one", "rest-api-tester")
        with self.assertRaisesRegex(ExtensionError, "blocked"):
            await self.service.execute("profile-one", "rest-api-tester", {"url": "http://127.0.0.1:8000/health"})

    async def test_agent_can_discover_and_use_an_enabled_json_extension(self):
        class Gateway:
            def __init__(self):
                self.calls = 0
                self.formatted = ""

            async def complete(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    self.asserted_tool = any(tool["function"]["name"] == "run_extension" for tool in kwargs["tools"])
                    return SimpleNamespace(model_used="test-model", content="", usage=TokenUsage(), tool_calls=[{"id": "extension-call", "function": {"name": "run_extension", "arguments": '{"extension_id":"json-formatter","input":{"content":"{\\"ok\\":true}"}}'}}])
                self.formatted = messages[-1]["content"]
                return SimpleNamespace(model_used="test-model", content="", usage=TokenUsage(), tool_calls=[{"id": "finish-call", "function": {"name": "finish", "arguments": '{"summary":"Formatted the JSON."}'}}])

        with tempfile.TemporaryDirectory() as workspace_path:
            workspaces = WorkspaceService([workspace_path])
            workspace_id, _ = workspaces.open_workspace(workspace_path, trusted=True)
            gateway = Gateway()
            self.service.install("profile-one", "json-formatter")
            enabled = self.service.agent_tools("profile-one", workspace_path)
            loop = AgentLoop(gateway, workspaces, edit_service=None)
            result = await loop.run(task_id="extension-agent-test", workspace_id=workspace_id, task="Format this JSON", context='{"ok":true}', progress=[], is_cancelled=lambda: False, extension_service=self.service, extension_profile_id="profile-one", enabled_extensions=enabled)
        self.assertTrue(gateway.asserted_tool)
        self.assertIn('"ok": true', json.loads(gateway.formatted)["result"])
        self.assertEqual(result.summary, "Formatted the JSON.")

    def test_untrusted_extension_and_unknown_settings_are_rejected(self):
        with self.assertRaisesRegex(ExtensionError, "trusted built-in"):
            self.service.install("profile-one", "../../untrusted")
        self.service.install("profile-one", "rest-api-tester")
        with self.assertRaisesRegex(ExtensionError, "unsupported"):
            self.service.configure("profile-one", "rest-api-tester", {"command": "arbitrary"})


class ExtensionRouteTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        app = create_app(extensions_db_path=Path(self.temp.name) / "routes.sqlite3")
        self.client = TestClient(app, headers={"X-Development-Token": app.state.session_token, "X-Mantis-Profile": "profile-route"})

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def test_install_lifecycle_and_invalid_id(self):
        catalog = self.client.get("/api/v1/extensions?category=Productivity")
        self.assertEqual(catalog.status_code, 200)
        self.assertEqual(len(catalog.json()), 6)
        installed = self.client.post("/api/v1/extensions/json-formatter/install", json={"scope": "user"})
        self.assertEqual(installed.status_code, 200)
        disabled = self.client.patch("/api/v1/extensions/json-formatter/enabled", json={"scope": "user", "enabled": False})
        self.assertFalse(disabled.json()["enabled"])
        ran = self.client.post("/api/v1/extensions/json-formatter/run", json={"input": {"content": "{\"x\":2}"}})
        self.assertEqual(ran.status_code, 400)
        enabled = self.client.patch("/api/v1/extensions/json-formatter/enabled", json={"scope": "user", "enabled": True})
        self.assertTrue(enabled.json()["enabled"])
        ran = self.client.post("/api/v1/extensions/json-formatter/run", json={"input": {"content": "{\"x\":2}"}})
        self.assertEqual(ran.status_code, 200)
        self.assertEqual(ran.json()["result"], '{\n  "x": 2\n}\n')
        self.assertEqual(self.client.delete("/api/v1/extensions/json-formatter?scope=user").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/extensions/not-a-real-extension").status_code, 400)

    def test_workspace_scope_requires_a_path_and_is_separate(self):
        missing = self.client.post("/api/v1/extensions/python-support/install", json={"scope": "workspace"})
        self.assertEqual(missing.status_code, 400)
        installed = self.client.post("/api/v1/extensions/python-support/install", json={"scope": "workspace", "workspace_path": r"C:\projects\alpha"})
        self.assertEqual(installed.status_code, 200)
        other = self.client.get("/api/v1/extensions/python-support?scope=workspace&workspace_path=C%3A%5Cprojects%5Cbeta")
        self.assertFalse(other.json()["installed"])

    def test_installations_are_separated_by_profile_header(self):
        self.client.post("/api/v1/extensions/python-support/install", json={"scope": "user"})
        other = TestClient(self.client.app, headers={"X-Development-Token": self.client.app.state.session_token, "X-Mantis-Profile": "another-profile"})
        try:
            item = other.get("/api/v1/extensions/python-support").json()
            self.assertFalse(item["installed"])
        finally:
            other.close()

