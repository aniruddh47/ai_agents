"""Bounded, evidence-first debugging state for the Mantis agent.

This module deliberately does not call a model.  Compiler, test and runtime
output is parsed locally first; a model may receive only the redacted,
structured evidence through the existing AgentLoop when a correction is
actually needed.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Iterable

from backend.core.security import redact_secrets


_PYTHON_LOCATION = re.compile(
    r"File\s+[\"'](?P<path>[^\"']+)[\"'],\s+line\s+(?P<line>\d+)"
    r"(?:,\s+in\s+(?P<symbol>[^\r\n]+))?",
    re.IGNORECASE,
)
_JS_LOCATION = re.compile(
    r"(?P<path>(?:[A-Za-z]:[\\/]|\.\.?[\\/]|[\w@.-]+[\\/])[^()\s:]+\.(?:py|js|mjs|cjs|ts|tsx|jsx|css|html|sql))"
    r":(?P<line>\d+)(?::(?P<column>\d+))?",
    re.IGNORECASE,
)
_ERROR_NAME = re.compile(
    r"(?P<name>(?:SyntaxError|TypeError|NameError|ImportError|ModuleNotFoundError|"
    r"ReferenceError|RangeError|AssertionError|RuntimeError|ValueError|KeyError|"
    r"PermissionError|TimeoutError|OperationalError|DatabaseError|IntegrityError|"
    r"ValidationError|Error|Exception|TS\d+|E\s+[^:]+))"
    r"\s*[:\-]?\s*(?P<message>[^\r\n]*)",
    re.IGNORECASE,
)
_TEST_FAILURE = re.compile(
    r"(?:FAILED|FAIL|failure|assert(?:ion)?(?:error)?|expected\s+.+\s+but\s+got)"
    r"[^\r\n]*",
    re.IGNORECASE,
)
_SUMMARY = re.compile(
    r"(?P<count>\d+)\s+(?P<kind>passed|failed|errors?|skipped|warnings?)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Diagnostic:
    error_id: str
    category: str
    message: str
    severity: str = "error"
    path: str | None = None
    line: int | None = None
    column: int | None = None
    symbol: str | None = None
    stack_trace: str = ""
    command: list[str] | None = None
    exit_code: int | None = None
    fingerprint: str = ""
    affected_files: list[str] | None = None
    related_diagnostics: list[str] | None = None
    timestamp: str = ""
    recovery_eligible: bool = True
    source: str = "verification"
    primary: bool = False
    baseline_status: str = "new"

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_id": self.error_id,
            "category": self.category,
            "message": self.message,
            "severity": self.severity,
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "function": self.symbol,
            "symbol": self.symbol,
            "stack_trace": self.stack_trace,
            "command": list(self.command or []),
            "exit_code": self.exit_code,
            "fingerprint": self.fingerprint,
            "affected_files": list(self.affected_files or []),
            "related_diagnostics": list(self.related_diagnostics or []),
            "timestamp": self.timestamp,
            "recovery_eligible": self.recovery_eligible,
            "source": self.source,
            "primary": self.primary,
            "baseline_status": self.baseline_status,
        }


def _category(name: str, message: str, command: Iterable[str] | None = None) -> str:
    value = f"{name} {message} {' '.join(command or [])}".lower()
    if name.lower() in {"syntaxerror", "typeerror", "nameerror", "valueerror", "keyerror", "runtimeerror", "referenceerror", "rangeerror", "operationalerror", "databaseerror", "integrityerror", "validationerror", "nullpointerexception"}:
        return "syntax_error" if name.lower() == "syntaxerror" else "type_error" if name.lower() == "typeerror" else "runtime_error"
    if any(item in value for item in ("modulenotfound", "importerror", "cannot find module", "no module named")):
        return "import_error"
    if any(item in value for item in ("package", "dependency", "npm err!", "pip install", "peer dep")):
        return "dependency_error"
    if any(item in value for item in ("syntaxerror", "syntax error", "parse error")):
        return "syntax_error"
    if re.search(r"\bts\d+\b|type error|type mismatch|mypy|typescript|tsc", value):
        return "type_error"
    if any(item in value for item in ("permission", "forbidden", "unauthorized", "access denied")):
        return "permission_error"
    if any(item in value for item in ("timeout", "timed out", "deadline exceeded")):
        return "timeout_error"
    if any(item in value for item in ("connection", "dns", "network", "fetch failed", "econnrefused", "http 5", "http 4")):
        return "network_error"
    if any(item in value for item in ("configuration", "config", "environment variable")):
        return "configuration_error"
    if any(item in value for item in ("build", "compile", "compiler")):
        return "compilation_error"
    if any(item in value for item in ("assertionerror", "assert", "failed", "failure", "fail", "pytest", "vitest", "jest")):
        return "test_failure"
    if any(item in value for item in ("traceback", "runtimeerror", "referenceerror", "null", "undefined", "exception")):
        return "runtime_error"
    return "runtime_error"


def _fingerprint(category: str, message: str, path: str | None, line: int | None) -> str:
    normalized = re.sub(r"\d+", "#", redact_secrets(message).strip().lower())
    raw = f"{category}|{path or ''}|{line or ''}|{normalized}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _safe_message(value: str, limit: int = 2_000) -> str:
    return redact_secrets(value.replace("\x00", " ").strip())[:limit]


def parse_diagnostics(
    output: str,
    *,
    command: Iterable[str] | None = None,
    exit_code: int | None = None,
    source: str = "verification",
    timestamp: str | None = None,
) -> list[Diagnostic]:
    """Parse common Python/JS/TS/test/API diagnostics without model calls."""

    safe = redact_secrets(str(output or ""))[:40_000]
    if not safe.strip() and (exit_code is None or exit_code == 0):
        return []
    lines = safe.splitlines()
    locations: list[tuple[str, int, int | None, str | None]] = []
    for match in _PYTHON_LOCATION.finditer(safe):
        locations.append((match.group("path"), int(match.group("line")), None, match.group("symbol")))
    for match in _JS_LOCATION.finditer(safe):
        locations.append((match.group("path"), int(match.group("line")), int(match.group("column")) if match.group("column") else None, None))
    default_location = locations[0] if locations else (None, None, None, None)
    candidates: list[tuple[str, str, tuple[str | None, int | None, int | None, str | None]]] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if _PYTHON_LOCATION.search(stripped):
            continue
        if _SUMMARY.search(stripped) and not re.search(r"\bFAILED\b", stripped):
            continue
        match = _ERROR_NAME.search(stripped)
        if match:
            name = match.group("name")
            message = _safe_message(stripped)
            location = next((item for item in locations if item[1] == next((int(n) for n in re.findall(r"\b\d+\b", stripped)[:1]), -1)), default_location)
            candidates.append((name, message, location))
            continue
        if _TEST_FAILURE.search(stripped) or re.search(r"\b(error|exception|failed)\b", stripped, re.IGNORECASE):
            candidates.append(("Failure", _safe_message(stripped), default_location))

    if not candidates and exit_code not in (None, 0):
        fallback = next((line.strip() for line in lines if line.strip()), f"Command exited with code {exit_code}")
        candidates.append(("Exit", _safe_message(fallback), default_location))

    now = timestamp or datetime.now(timezone.utc).isoformat()
    result: list[Diagnostic] = []
    seen: set[str] = set()
    for name, message, location in candidates:
        path, line, column, symbol = location
        category = _category(name, message, command)
        fingerprint = _fingerprint(category, message, path, line)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        affected = [path] if path else []
        diagnostic = Diagnostic(
            error_id=f"diag-{fingerprint}",
            category=category,
            message=message,
            severity="warning" if "warning" in message.lower() else "error",
            path=path,
            line=line,
            column=column,
            symbol=symbol,
            stack_trace=_safe_message(safe[max(0, safe.find(message[:40])) - 300:max(0, safe.find(message[:40])) + 1_500]) if "traceback" in safe.lower() else "",
            command=list(command or []),
            exit_code=exit_code,
            fingerprint=fingerprint,
            affected_files=affected,
            related_diagnostics=[],
            timestamp=now,
            recovery_eligible=category not in {"permission_error", "dependency_error", "configuration_error"},
            source=source,
            primary=not result,
        )
        result.append(diagnostic)
    if result:
        primary = result[0]
        related = [item.error_id for item in result[1:]]
        result[0] = replace(primary, related_diagnostics=related)
    return result


def parse_test_summary(output: str) -> dict[str, int]:
    summary = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "warnings": 0}
    for match in _SUMMARY.finditer(redact_secrets(output or "")):
        kind = match.group("kind").lower()
        key = "errors" if kind.startswith("error") else kind
        summary[key] = summary.get(key, 0) + int(match.group("count"))
    return summary


def hash_content(content: str | None) -> str | None:
    return hashlib.sha256(content.encode("utf-8")).hexdigest() if content is not None else None


@dataclass(frozen=True)
class CorrectionLimits:
    max_attempts_per_error: int = 3
    max_total_attempts: int = 8
    max_identical_failed_actions: int = 2
    max_tool_steps: int = 30
    verification_timeout_seconds: int = 120


class DebuggingEngine:
    """State machine helpers used by AgentService and verification routes."""

    def __init__(self, limits: CorrectionLimits | None = None):
        self.limits = limits or CorrectionLimits()

    def new_state(self) -> dict[str, Any]:
        return {
            "stage": "idle",
            "diagnostics": [],
            "primary_diagnostic_id": None,
            "hypotheses": [],
            "confirmed_root_cause": None,
            "correction_attempt": 0,
            "total_correction_attempts": 0,
            "max_correction_attempts": self.limits.max_attempts_per_error,
            "max_total_corrections": self.limits.max_total_attempts,
            "max_identical_failed_actions": self.limits.max_identical_failed_actions,
            "max_tool_steps": self.limits.max_tool_steps,
            "tool_steps": 0,
            "identical_failed_actions": {},
            "correction_history": [],
            "baseline": {"diagnostics": [], "file_hashes": {}, "test_summary": {}},
            "verification_command": [],
            "verification_timeout_seconds": self.limits.verification_timeout_seconds,
            "verification_result": None,
            "affected_files": [],
            "remaining_failures": [],
            "new_regressions": [],
            "preexisting_failures": [],
            "regression_summary": {"new_failed": 0, "resolved_failed": 0},
            "checkpoint_id": None,
            "checkpoint_available": False,
            "approval_required": True,
            "unresolved": False,
        }

    def begin(self, state: dict[str, Any] | None = None, *, file_hashes: dict[str, str | None] | None = None, checkpoint_id: str | None = None) -> dict[str, Any]:
        value = self.new_state() if state is None else state
        value["stage"] = "baseline_collected"
        value["baseline"] = {"diagnostics": [], "file_hashes": file_hashes or {}, "test_summary": {}}
        value["checkpoint_id"] = checkpoint_id
        value["checkpoint_available"] = bool(checkpoint_id)
        return value

    def record_baseline(
        self,
        state: dict[str, Any],
        *,
        command: Iterable[str] | None = None,
        exit_code: int | None = None,
        stdout: str = "",
        stderr: str = "",
        file_hashes: dict[str, str | None] | None = None,
    ) -> dict[str, Any]:
        """Capture a pre-change verification result for regression detection."""
        diagnostics = parse_diagnostics(f"{stdout}\n{stderr}", command=command, exit_code=exit_code, source="baseline")
        state.setdefault("baseline", {})["diagnostics"] = [item.to_dict() for item in diagnostics]
        state["baseline"]["file_hashes"] = dict(file_hashes or state.get("baseline", {}).get("file_hashes", {}))
        state["baseline"]["test_summary"] = parse_test_summary(f"{stdout}\n{stderr}")
        state["stage"] = "baseline_collected"
        return state

    def record_verification(
        self,
        state: dict[str, Any],
        *,
        command: Iterable[str],
        exit_code: int | None,
        stdout: str = "",
        stderr: str = "",
        file_hashes: dict[str, str | None] | None = None,
        source: str = "verification",
    ) -> dict[str, Any]:
        combined = f"{stdout}\n{stderr}".strip()
        diagnostics = parse_diagnostics(combined, command=command, exit_code=exit_code, source=source)
        baseline = state.setdefault("baseline", {"diagnostics": [], "file_hashes": {}, "test_summary": {}})
        baseline_fingerprints = {item.get("fingerprint") for item in baseline.get("diagnostics", []) if isinstance(item, dict)}
        normalized: list[dict[str, Any]] = []
        for item in diagnostics:
            value = item.to_dict()
            value["baseline_status"] = "preexisting" if item.fingerprint in baseline_fingerprints else "new"
            normalized.append(value)
        summary = parse_test_summary(combined)
        result = {
            "command": list(command),
            "exit_code": exit_code,
            "stdout": redact_secrets(stdout or "")[:4_000],
            "stderr": redact_secrets(stderr or "")[:4_000],
            "test_summary": summary,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        state["verification_command"] = list(command)
        state["verification_result"] = result
        state["diagnostics"] = normalized
        state["primary_diagnostic_id"] = normalized[0]["error_id"] if normalized else None
        state["affected_files"] = sorted({path for item in normalized for path in item.get("affected_files", []) if path})
        state["remaining_failures"] = [item["message"] for item in normalized]
        state["new_regressions"] = [item for item in normalized if item.get("baseline_status") == "new"]
        state["preexisting_failures"] = [item for item in normalized if item.get("baseline_status") == "preexisting"]
        baseline_summary = baseline.get("test_summary", {}) or {}
        state["regression_summary"] = {
            "new_failed": max(0, int(summary.get("failed", 0)) - int(baseline_summary.get("failed", 0))),
            "resolved_failed": max(0, int(baseline_summary.get("failed", 0)) - int(summary.get("failed", 0))),
        }
        state["hypotheses"] = self._hypotheses(normalized)
        state["confirmed_root_cause"] = self._root_cause(normalized)
        state["stage"] = "verified" if exit_code == 0 and not normalized else "diagnosed"
        state["unresolved"] = bool(normalized) or exit_code not in (None, 0)
        if exit_code == 0 and not normalized:
            state["remaining_failures"] = []
        if file_hashes is not None:
            state["current_file_hashes"] = dict(file_hashes)
        return state

    def can_attempt(self, state: dict[str, Any], *, diagnostic_fingerprint: str | None = None, patch_fingerprint: str | None = None) -> tuple[bool, str]:
        if state.get("total_correction_attempts", 0) >= self.limits.max_total_attempts:
            return False, "Total correction-attempt budget exhausted."
        if state.get("correction_attempt", 0) >= self.limits.max_attempts_per_error:
            return False, "Correction-attempt limit for this diagnostic exhausted."
        if state.get("tool_steps", 0) >= self.limits.max_tool_steps:
            return False, "Debugging tool-step budget exhausted."
        if patch_fingerprint:
            failures = state.setdefault("identical_failed_actions", {})
            if int(failures.get(patch_fingerprint, 0)) >= self.limits.max_identical_failed_actions:
                return False, "The identical correction already failed twice."
        return True, "Correction attempt is within the configured budget."

    def record_correction(
        self,
        state: dict[str, Any],
        *,
        diagnostic_id: str | None,
        root_cause: str,
        affected_files: list[str],
        intended_outcome: str,
        verification_method: list[str],
        patch_fingerprint: str,
        approval_state: str = "pending",
        application_state: str = "proposed",
        verification_result: str = "pending",
    ) -> dict[str, Any]:
        allowed, reason = self.can_attempt(state, diagnostic_fingerprint=diagnostic_id, patch_fingerprint=patch_fingerprint)
        if not allowed:
            state["stage"] = "retry_exhausted"
            state["unresolved"] = True
            state["remaining_failures"] = [reason, *state.get("remaining_failures", [])]
            return state
        attempt_number = int(state.get("total_correction_attempts", 0)) + 1
        entry = {
            "attempt": attempt_number,
            "diagnostic_id": diagnostic_id,
            "root_cause": redact_secrets(root_cause)[:2_000],
            "affected_files": list(dict.fromkeys(affected_files)),
            "intended_outcome": redact_secrets(intended_outcome)[:1_000],
            "verification_method": list(verification_method),
            "patch_fingerprint": patch_fingerprint,
            "approval_state": approval_state,
            "application_state": application_state,
            "verification_result": verification_result,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        state.setdefault("correction_history", []).append(entry)
        state["correction_attempt"] = int(state.get("correction_attempt", 0)) + 1
        state["total_correction_attempts"] = attempt_number
        state["affected_files"] = list(dict.fromkeys([*state.get("affected_files", []), *affected_files]))
        state["verification_command"] = list(verification_method)
        state["stage"] = "correction_proposed" if approval_state == "pending" else "correcting"
        state["approval_required"] = approval_state == "pending"
        state["tool_steps"] = int(state.get("tool_steps", 0)) + 1
        return state

    def complete_correction(self, state: dict[str, Any], *, patch_fingerprint: str, applied: bool, verification_passed: bool, verification_output: str = "") -> dict[str, Any]:
        history = state.get("correction_history", [])
        if history:
            history[-1]["application_state"] = "applied" if applied else "failed"
            history[-1]["verification_result"] = "passed" if verification_passed else "failed"
        if not verification_passed:
            failures = state.setdefault("identical_failed_actions", {})
            failures[patch_fingerprint] = int(failures.get(patch_fingerprint, 0)) + 1
            state["stage"] = "diagnosed"
            state["unresolved"] = True
            state["remaining_failures"] = [redact_secrets(verification_output)[:2_000], *state.get("remaining_failures", [])] if verification_output else state.get("remaining_failures", [])
            allowed, reason = self.can_attempt(state, patch_fingerprint=patch_fingerprint)
            if not allowed:
                state["stage"] = "retry_exhausted"
                state["remaining_failures"] = [reason, *state.get("remaining_failures", [])]
        else:
            state["stage"] = "verified"
            state["unresolved"] = False
            state["remaining_failures"] = []
        return state

    @staticmethod
    def _hypotheses(diagnostics: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not diagnostics:
            return []
        primary = diagnostics[0]
        return [{
            "statement": f"{primary.get('category', 'runtime_error')} is the most likely cause of: {primary.get('message', '')}",
            "evidence": [primary.get("error_id")],
            "confidence": "confirmed" if primary.get("path") and primary.get("line") else "candidate",
        }]

    @staticmethod
    def _root_cause(diagnostics: list[dict[str, Any]]) -> str | None:
        if not diagnostics:
            return None
        primary = diagnostics[0]
        location = f" at {primary['path']}:{primary['line']}" if primary.get("path") and primary.get("line") else ""
        return f"{primary.get('category', 'runtime_error')}{location}: {primary.get('message', '')}"

    @staticmethod
    def progress_for(state: dict[str, Any]) -> list[str]:
        stage = state.get("stage")
        if stage == "baseline_collected":
            return ["Baseline captured before corrective changes"]
        if stage == "diagnosed":
            return ["Inspecting the reported error", f"Found {len(state.get('diagnostics', []))} diagnostic(s)", "Root cause remains under investigation"]
        if stage == "correction_proposed":
            return [f"Preparing correction attempt {state.get('total_correction_attempts', 0)}", "Waiting for approval"]
        if stage == "correcting":
            return [f"Applying correction attempt {state.get('total_correction_attempts', 0)}"]
        if stage == "verified":
            return ["Correction applied", "Verification passed"]
        if stage == "retry_exhausted":
            return ["Correction retry budget exhausted", "Preserving task state and reporting the remaining blocker"]
        return []


__all__ = [
    "CorrectionLimits",
    "Diagnostic",
    "DebuggingEngine",
    "hash_content",
    "parse_diagnostics",
    "parse_test_summary",
]
