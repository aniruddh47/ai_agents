"""Deterministic offline provider for tests and local development."""

import json

from backend.core.schemas import ProviderRequest, ProviderResponse, TokenUsage

from .base_provider import BaseProvider


class MockProvider(BaseProvider):
    def __init__(self, response_text: str = "Mock response"):
        self.response_text = response_text
        self.calls: list[ProviderRequest] = []

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        self.calls.append(request)
        content = self.response_text
        if request.response_format and request.response_format.get("type") == "json_object":
            content = json.dumps({"status": "ok", "message": self.response_text})
        return ProviderResponse(
            content=content,
            model=request.model_id,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

