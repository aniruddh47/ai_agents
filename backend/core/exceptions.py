"""Typed exceptions used by the common agent framework."""


class FrameworkError(Exception):
    """Base exception with a stable machine-readable error code."""

    code = "framework_error"

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code


class ConfigurationError(FrameworkError):
    code = "configuration_error"


class UnauthorizedModelError(FrameworkError):
    code = "unauthorized_model"


class ProviderError(FrameworkError):
    code = "provider_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        category: str | None = None,
        retry_after_seconds: float | None = None,
        status_code: int | None = None,
        body: str | None = None,
        next_retry_at: float | None = None,
    ):
        super().__init__(message, code=code)
        self.category = category or self.code
        self.retry_after_seconds = retry_after_seconds
        self.status_code = status_code
        self.body = body
        self.next_retry_at = next_retry_at


class RateLimitError(ProviderError):
    code = "rate_limit"


class ModelTimeoutError(ProviderError):
    code = "model_timeout"


class InvalidModelResponseError(ProviderError):
    code = "invalid_model_response"

