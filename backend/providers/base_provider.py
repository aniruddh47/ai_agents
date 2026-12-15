"""Provider abstraction used by the model gateway."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from backend.core.schemas import ProviderRequest, ProviderResponse


class BaseProvider(ABC):
    @abstractmethod
    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        """Execute one provider request."""

    async def stream(self, request: ProviderRequest) -> AsyncIterator[str]:
        """Stream text, falling back to the provider's complete implementation."""
        response = await self.complete(request)
        if response.content:
            yield response.content

