import json
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

from backend.services.advanced_extensions import run_read_only, scan_secrets, vulnerability_scan
from backend.services.extension_service import ExtensionService


class AdvancedExtensionTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.service = ExtensionService(self.root / "extensions.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_catalog_adds_all_26_without_removing_original_entries(self):
        catalog = self.service.catalog("advanced-test-profile")
        self.assertEqual(len(catalog), 56)
        self.assertEqual(sum(1 for item in catalog if item["publisher"] == "Mantis"), 56)
        self.assertTrue(all(item["version"] == "1.0.0" for item in catalog))
        self.assertTrue(all("permissions" in item and "dependencies" in item for item in catalog))
        self.assertTrue(all(self.service.install("advanced-test-profile", item["id"])["enabled"] for item in catalog[30:]))

    async def test_secret_scan_masks_findings_and_skips_env_files(self):
        (self.root / "source.py").write_text('api_key = "ghp_123456789012345678901234567890123456"\n', encoding="utf-8")
        (self.root / ".env").write_text("PASSWORD=private-never-report-this\n", encoding="utf-8")
        result = scan_secrets(self.root)
        serialized = json.dumps(result)
        self.assertIn("[redacted]", serialized)
        self.assertNotIn("ghp_123456789012345678901234567890123456", serialized)
        self.assertNotIn("private-never-report-this", serialized)

    async def test_search_quality_and_environment_inventory_are_read_only(self):
        (self.root / "main.py").write_text("class Worker:\n    def run(self):\n        TODO = 1\n", encoding="utf-8")
        (self.root / ".env.example").write_text("API_URL=https://example.test\nAPI_KEY=\n", encoding="utf-8")
        search = run_read_only("advanced-code-search", self.root, {"query": "class Worker"})
        quality = run_read_only("code-quality-dashboard", self.root, {})
        environment = run_read_only("environment-manager", self.root, {})
        self.assertEqual(search["matches"][0]["line"], 1)
        self.assertEqual(quality["python_functions"][0]["name"], "run")
        self.assertEqual(environment["template_keys"], ["API_KEY", "API_URL"])
        self.assertFalse(environment["secret_values_read"])

    async def test_quality_report_detects_duplicate_blocks_with_locations(self):
        block = """def normalize(value):
    value = value.strip()
    value = value.lower()
    value = value.replace('-', '_')
    return value
"""
        (self.root / "one.py").write_text(block, encoding="utf-8")
        (self.root / "two.py").write_text(block, encoding="utf-8")

        report = run_read_only("code-quality-dashboard", self.root, {})

        self.assertTrue(report["duplicate_blocks"])
        matches = report["duplicate_blocks"][0]
        self.assertEqual({item["path"] for item in matches["locations"]}, {"one.py", "two.py"})
        self.assertEqual(matches["similarity"], "exact normalized five-line block")

    async def test_workflow_validation_and_coverage_report(self):
        self.service.install("advanced-test-profile", "github-actions-builder")
        yaml = "name: checks\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        valid = await self.service.execute("advanced-test-profile", "github-actions-builder", {"content": yaml}, workspace_path=str(self.root))
        self.assertTrue(valid["valid"])
        (self.root / "coverage.xml").write_text('<coverage line-rate="0.5"><packages><package name=""><classes><class filename="src/a.py" line-rate="0.5"><lines><line number="1" hits="0"/><line number="2" hits="1"/></lines></class></classes></package></packages></coverage>', encoding="utf-8")
        report = run_read_only("code-coverage-analyzer", self.root, {})
        self.assertEqual(report["line_rate"], 50.0)
        self.assertEqual(report["files"][0]["uncovered_lines"], ["1"])

    async def test_notebook_preview_does_not_execute_cells(self):
        notebook = {"cells": [{"cell_type": "code", "source": ["print('not executed')"], "outputs": []}]}
        (self.root / "sample.ipynb").write_text(json.dumps(notebook), encoding="utf-8")
        result = run_read_only("jupyter-notebook-support", self.root, {"path": "sample.ipynb"})
        self.assertIn("not executed", result["cells"][0]["source"])
        self.assertIn("read-only", result["execution"])

    async def test_vulnerability_scan_requires_explicit_network_confirmation(self):
        with self.assertRaisesRegex(ValueError, "Confirm access"):
            vulnerability_scan(self.root, confirmed=False)

