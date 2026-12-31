"""Deterministic offline provider for tests and local development."""

import json
from typing import Any

from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage
from backend.core.exceptions import ProviderError
from backend.services.tool_protocol import validate_scripted_history

from .base_provider import BaseProvider


class MockProvider(BaseProvider):
    name = "mock"
    is_live = False

    def __init__(
        self,
        response_text: str = "Mock response",
        scripted_responses: list[dict[str, Any] | Exception] | None = None,
    ):
        self.response_text = response_text
        self.scripted_responses = scripted_responses or []
        self._script_index = 0
        self.calls: list[ProviderRequest] = []

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        try:
            validate_scripted_history(request.messages)
        except ValueError as exc:
            raise ProviderError(
                f"bad_request: {exc}", code="bad_request", category="bad_request", status_code=400
            ) from exc
        # Tests and offline benchmarks inspect these after later agent-loop
        # iterations. Snapshot now so caller mutations cannot rewrite history.
        self.calls.append(request.model_copy(deep=True))
        if self._script_index < len(self.scripted_responses):
            scripted = self.scripted_responses[self._script_index]
            self._script_index += 1
            if isinstance(scripted, Exception):
                raise scripted
            return ProviderResponse(
                content=str(scripted.get("content", "")),
                model=request.model_id,
                tool_calls=list(scripted.get("tool_calls", [])),
                usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                stop_reason=str(scripted.get("stop_reason")) if scripted.get("stop_reason") else None,
            )
        content = self.response_text
        if request.response_format and request.response_format.get("type") == "json_object":
            edit_fixture = self._edit_fixture(request)
            content = json.dumps(edit_fixture if edit_fixture is not None else {"status": "ok", "message": self.response_text})
        return ProviderResponse(
            content=content,
            model=request.model_id,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

    @staticmethod
    def _edit_fixture(request: ProviderRequest) -> dict[str, Any] | None:
        system = "\n".join(str(message.get("content", "")) for message in request.messages if message.get("role") == "system")
        if "You are Mantis Edit Mode" not in system:
            return None
        user = "\n".join(str(message.get("content", "")) for message in request.messages if message.get("role") == "user")
        task = user.lower()
        changes: list[dict[str, Any]]
        if "calculator.py" in task and all(word in task for word in ("addition", "subtraction", "multiplication", "division")):
            changes = [{"path": "calculator.py", "change_type": "create", "original_hash": None, "proposed_content": "def add(a, b):\n    return a + b\n\ndef subtract(a, b):\n    return a - b\n\ndef multiply(a, b):\n    return a * b\n\ndef divide(a, b):\n    if b == 0:\n        raise ZeroDivisionError(\"division by zero\")\n    return a / b\n", "explanation": "Create the requested calculator operations with division-by-zero handling."}]
        elif "javascript" in task and ("correct" in task or "bug" in task or "fix" in task):
            changes = [{"path": "src/utils.js", "change_type": "modify" if "existing" in task or "fix" in task else "create", "original_hash": None, "proposed_content": "export function add(a, b) {\n  return Number(a) + Number(b);\n}\n", "explanation": "Provide a deterministic corrected JavaScript function fixture."}]
        elif "typescript" in task or ".ts" in task:
            changes = [{"path": "src/example.ts", "change_type": "modify" if "modify" in task or "update" in task else "create", "original_hash": None, "proposed_content": "export function greet(name: string): string {\n  return `Hello, ${name}`;\n}\n", "explanation": "Provide a deterministic typed TypeScript fixture."}]
        elif "html" in task and "css" in task and ("multi" in task or "create" in task):
            changes = [
                {"path": "index.html", "change_type": "create", "original_hash": None, "proposed_content": "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Login</title><link rel=\"stylesheet\" href=\"styles.css\"></head><body><main><form><h1>Sign in</h1><label>Email<input type=\"email\" autocomplete=\"username\" required></label><label>Password<input type=\"password\" autocomplete=\"current-password\" required></label><button>Sign in</button></form></main><script src=\"script.js\"></script></body></html>\n", "explanation": "Create an accessible login form."},
                {"path": "styles.css", "change_type": "create", "original_hash": None, "proposed_content": "*{box-sizing:border-box}body{margin:0;font:16px system-ui;background:#f4f5f7;color:#17202a}main{min-height:100vh;display:grid;place-items:center}form{display:grid;gap:1rem;width:min(24rem,90vw);padding:2rem;background:white;border-radius:12px;box-shadow:0 8px 30px #0002}label{display:grid;gap:.35rem}input,button{font:inherit;padding:.7rem;border:1px solid #89939e;border-radius:6px}button{background:#17202a;color:white}\n", "explanation": "Add responsive login page styling.", "depends_on": ["index.html"]},
                {"path": "script.js", "change_type": "create", "original_hash": None, "proposed_content": "const form = document.querySelector('form');\nform?.addEventListener('submit', (event) => { event.preventDefault(); });\n", "explanation": "Add a small local form handler.", "depends_on": ["index.html", "styles.css"]},
            ]
        elif "css" in task and ("style" in task or "styling" in task):
            changes = [{"path": "styles.css", "change_type": "modify" if "update" in task or "existing" in task else "create", "original_hash": None, "proposed_content": "*{box-sizing:border-box}body{margin:0;font:16px system-ui;background:#f4f5f7;color:#17202a}main{min-height:100vh;display:grid;place-items:center}.card{width:min(28rem,92vw);padding:2rem;border-radius:12px;background:#fff;box-shadow:0 8px 30px #0002}\n", "explanation": "Provide deterministic responsive CSS styling."}]
        elif "readme" in task:
            changes = [{"path": "README.md", "change_type": "modify" if "update" in task or "revise" in task else "create", "original_hash": None, "proposed_content": "# Project\n\nA small project.\n\n## Development\n\nRun the project tests with the documented test command for your environment.\n", "explanation": "Provide a deterministic README documentation fixture."}]
        elif "test" in task and ("unit" in task or "create" in task):
            changes = [{"path": "tests/test_example.py", "change_type": "create", "original_hash": None, "proposed_content": "def test_example():\n    assert 1 + 1 == 2\n", "explanation": "Create a minimal deterministic unit test fixture."}]
        elif "python" in task and ("function" in task or "addition" in task):
            changes = [{"path": "example.py", "change_type": "modify" if "modify" in task or "update" in task or "fix" in task else "create", "original_hash": None, "proposed_content": "def add(a, b):\n    return a + b\n", "explanation": "Create a deterministic Python function fixture."}]
        elif "login" in task and "html" in task:
            changes = [{"path": "login.html", "change_type": "modify" if "update" in task or "existing" in task else "create", "original_hash": None, "proposed_content": "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\"><title>Login</title></head><body><main><form><label>Email<input type=\"email\" required></label><label>Password<input type=\"password\" required></label><button>Sign in</button></form></main></body></html>\n", "explanation": "Create an accessible HTML login form."}]
        else:
            return {"summary": "Offline MockProvider limitation", "changes": []}
        return {"summary": "Offline fixture proposal (simulated; not generated by Claude)", "changes": changes}

