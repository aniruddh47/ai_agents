"""Provider abstraction used by the model gateway."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

from backend.core.schemas import ProviderRequest, ProviderResponse


class BaseProvider(ABC):
    name = "unknown"
    is_live = True

    @abstractmethod
    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        """Execute one provider request."""

    async def stream(self, request: ProviderRequest) -> AsyncIterator[dict[str, Any]]:
        """Stream provider-native events when supported."""
        raise NotImplementedError(f"Provider {self.name} does not support streaming")

