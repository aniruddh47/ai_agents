import json

import pytest

from backend.core.schemas import ProviderRequest
from backend.providers.mock_provider import MockProvider


@pytest.mark.parametrize(
    ("task", "expected_paths", "expected_type"),
    [
        ("Add a Python function for addition", ["example.py"], "create"),
        ("Modify the existing Python function", ["example.py"], "modify"),
        ("Fix the existing JavaScript function", ["src/utils.js"], "modify"),
        ("Modify the TypeScript module", ["src/example.ts"], "modify"),
        ("Create an HTML CSS JS multi-file login page", ["index.html", "styles.css", "script.js"], "create"),
        ("Style a responsive CSS layout", ["styles.css"], "create"),
        ("Update the README documentation", ["README.md"], "modify"),
        ("Create a unit test", ["tests/test_example.py"], "create"),
        ("Create an HTML login page", ["login.html"], "create"),
    ],
)
@pytest.mark.asyncio
async def test_mockprovider_has_deterministic_edit_fixture(task, expected_paths, expected_type):
    provider = MockProvider()
    response = await provider.complete(ProviderRequest(
        model_id="offline-fixture",
        messages=[
            {"role": "system", "content": "You are Mantis Edit Mode. Generate a proposed change set only."},
            {"role": "user", "content": f"Task:\n{task}\n\nAuthorized workspace context:"},
        ],
        response_format={"type": "json_object"},
    ))
    body = json.loads(response.content)
    assert "Offline fixture proposal" in body["summary"]
    assert [change["path"] for change in body["changes"]] == expected_paths
    assert all(change["change_type"] == expected_type for change in body["changes"])
    assert all(change["proposed_content"] for change in body["changes"])
