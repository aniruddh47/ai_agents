"""Provider abstraction used by the model gateway."""

from abc import ABC, abstractmethod

from backend.core.schemas import ProviderRequest, ProviderResponse


class BaseProvider(ABC):
    @abstractmethod
    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        """Execute one provider request."""

