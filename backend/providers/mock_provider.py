"""Deterministic offline provider for tests and local development."""

import json
from typing import Any

from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage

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
            )
        content = self.response_text
        if request.response_format and request.response_format.get("type") == "json_object":
            content = json.dumps({"status": "ok", "message": self.response_text})
        return ProviderResponse(
            content=content,
            model=request.model_id,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

