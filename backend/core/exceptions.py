"""Typed exceptions used by the common agent framework."""


class FrameworkError(Exception):
    """Base exception with a stable machine-readable error code."""

    code = "framework_error"

    def __init__(self, message: str, *, code: str | None = None, category: str | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if category:
            self.category = category


class ConfigurationError(FrameworkError):
    code = "configuration_error"


class UnauthorizedModelError(FrameworkError):
    code = "unauthorized_model"


class ProviderError(FrameworkError):
    code = "provider_error"


class RateLimitError(ProviderError):
    code = "rate_limit"


class ModelTimeoutError(ProviderError):
    code = "model_timeout"


class InvalidModelResponseError(ProviderError):
    code = "invalid_model_response"

