"""Stable error taxonomy and bounded recovery policy for agent actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.providers.errors import classify_provider_error


ERROR_TYPES = {
    "model_error", "provider_error", "network_error", "tool_error", "file_error",
    "permission_error", "compilation_error", "runtime_error", "test_failure",
    "dependency_error", "configuration_error", "syntax_error", "type_error", "import_error", "timeout_error", "unknown_error",
}


@dataclass(frozen=True)
class ErrorPolicy:
    category: str
    retryable: bool
    max_attempts: int
    recovery: str
    evidence_required: str
    escalate: str
    stop_condition: str


POLICIES: dict[str, ErrorPolicy] = {
    "model_error": ErrorPolicy("model_error", True, 2, "Validate the response and retry with a bounded correction.", "A provider response or validation error.", "Use the same approved model only.", "Repeated malformed responses."),
    "provider_error": ErrorPolicy("provider_error", True, 2, "Apply the gateway retry policy and preserve the checkpoint.", "Normalized provider error.", "Surface provider status to the user.", "Retry budget exhausted."),
    "network_error": ErrorPolicy("network_error", True, 2, "Retry with backoff; do not change code or model tier.", "Connection or DNS evidence.", "Wait for provider recovery.", "Repeated network failure."),
    "tool_error": ErrorPolicy("tool_error", True, 2, "Validate arguments, reread the relevant result, then try a different action.", "Tool returned an error.", "Ask for clarification if evidence is insufficient.", "Same tool error repeats."),
    "file_error": ErrorPolicy("file_error", True, 2, "Refresh the workspace/index and confirm the path before retrying.", "Missing or unreadable file evidence.", "Ask for the correct path.", "Path remains unavailable."),
    "permission_error": ErrorPolicy("permission_error", False, 1, "Stop and request the required approval or scope.", "Workspace or approval denial.", "User decision required.", "Never bypass permissions."),
    "compilation_error": ErrorPolicy("compilation_error", True, 2, "Inspect the exact compiler output and make a minimal correction.", "Compiler/type-check output.", "Do not escalate model tier solely for infrastructure.", "Same diagnostic repeats."),
    "runtime_error": ErrorPolicy("runtime_error", True, 2, "Reproduce safely and inspect the failing path before editing.", "Runtime traceback or exit output.", "Ask for missing runtime context.", "Reproduction is unavailable."),
    "test_failure": ErrorPolicy("test_failure", True, 2, "Read the failing test output and fix only the proven cause.", "Actual test command output.", "Report remaining failures.", "No new evidence after retry."),
    "dependency_error": ErrorPolicy("dependency_error", False, 1, "Inspect the manifest and existing lockfile; do not install without authorization.", "Dependency resolver output.", "Ask before changing dependencies.", "Required package is unavailable."),
    "configuration_error": ErrorPolicy("configuration_error", False, 1, "Validate configuration without exposing credentials.", "Configuration validation output.", "User configuration change required.", "Invalid configuration persists."),
    "syntax_error": ErrorPolicy("syntax_error", True, 3, "Inspect the exact source location and apply a minimal syntax correction.", "Compiler or interpreter location evidence.", "Re-read the surrounding source; do not rewrite the file.", "The same syntax diagnostic repeats."),
    "type_error": ErrorPolicy("type_error", True, 3, "Inspect the declared type, call site and related interface before changing the narrowest contract.", "Type checker output and relevant declarations.", "Preserve type safety; do not add any or suppressions as a shortcut.", "The same type diagnostic repeats."),
    "import_error": ErrorPolicy("import_error", True, 2, "Confirm the module path, package manifest and resolver before editing imports.", "File existence and module-resolution evidence.", "Request dependency approval if installation is required.", "The module remains unavailable."),
    "timeout_error": ErrorPolicy("timeout_error", True, 2, "Preserve the process boundary, inspect the command and retry only with changed evidence.", "Actual timeout and process cleanup evidence.", "Do not change application code to hide an infrastructure timeout.", "The command times out again."),
    "unknown_error": ErrorPolicy("unknown_error", False, 1, "Stop, preserve state and report the exact safe error.", "Insufficient evidence.", "User investigation required.", "Cause is not established."),
}


def classify_execution_error(error: Any, *, operation: str = "tool") -> ErrorPolicy:
    """Classify tool/model/command failures without exposing secrets."""
    code = str(getattr(error, "code", "") or "").lower()
    category = str(getattr(error, "category", "") or "").lower()
    message = str(error).lower()
    if code in {"configuration_error", "missing_api_key", "zero_spending_authorization"}:
        return POLICIES["configuration_error"]
    if category in {"rate_limited", "capacity", "timeout", "network", "auth", "bad_request", "model_not_found", "context_too_long", "malformed_tool_call", "stream_interrupted"} or code in {"rate_limit", "rate_limited", "network_unavailable", "model_timeout", "invalid_api_key"}:
        provider = classify_provider_error(error)
        mapped = "network_error" if provider.category in {"network", "timeout"} else "model_error" if provider.category in {"malformed_tool_call", "bad_request", "context_too_long"} else "provider_error"
        return POLICIES[mapped]
    if any(marker in message for marker in ("permission", "approval", "not authorized", "outside the task", "sensitive file")):
        return POLICIES["permission_error"]
    if any(marker in message for marker in ("network", "connection refused", "dns", "connecterror")):
        return POLICIES["network_error"]
    if any(marker in message for marker in ("syntaxerror", "compile", "type error", "tsc", "mypy")):
        return POLICIES["compilation_error"]
    if any(marker in message for marker in ("pytest", "test failed", "assertionerror", "failing test")):
        return POLICIES["test_failure"]
    if any(marker in message for marker in ("modulenotfound", "importerror", "package", "dependency")):
        return POLICIES["dependency_error"]
    if any(marker in message for marker in ("filenotfound", "file not found", "no such file", "path")):
        return POLICIES["file_error"]
    if operation == "command" or any(marker in message for marker in ("traceback", "runtime", "exit code")):
        return POLICIES["runtime_error"]
    return POLICIES["tool_error"] if operation == "tool" else POLICIES["unknown_error"]


def error_metadata(error: Any, *, operation: str = "tool") -> dict[str, Any]:
    policy = classify_execution_error(error, operation=operation)
    return {
        "error_category": policy.category,
        "retryable": policy.retryable,
        "max_attempts": policy.max_attempts,
        "recovery": policy.recovery,
        "stop_condition": policy.stop_condition,
    }
