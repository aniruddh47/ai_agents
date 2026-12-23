"""Local-session authentication and origin checks for Mantis."""

from __future__ import annotations

import hmac
import json
import re
import time
from collections import defaultdict, deque
from collections.abc import Iterable
from typing import Any


DEFAULT_ALLOWED_ORIGINS = frozenset(
    {
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:5174",
        "http://localhost:5174",
        "http://127.0.0.1:5175",
        "http://localhost:5175",
        "http://127.0.0.1:5180",
        "http://localhost:5180",
        "http://127.0.0.1:8001",
        "http://localhost:8001",
    }
)

SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:gsk_[A-Za-z0-9_-]{12,}|sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b"),
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?key|secret|token|password|private[_-]?key)\s*[:=]\s*['\"]?[^\s,;'\"]+"),
)
REDACTION_PLACEHOLDER = "[redacted]"
_REDACTION_SENTINEL = "\x00mantis-redaction-placeholder\x00"


def redact_secrets(value: str, *, replacement: str = "[redacted]") -> str:
    """Redact common provider, cloud, source-control, and key material."""

    # Protect placeholders that were already present in source text. Without
    # this sentinel, the generic assignment rule would treat a literal
    # ``API_KEY=[redacted]`` as a fresh secret and rewrite the whole assignment.
    redacted = value.replace(replacement, _REDACTION_SENTINEL)
    # Run assignment-shaped rules first so a generated placeholder cannot be
    # mistaken for a literal assignment on a later pass. The literal sentinel
    # still keeps source text such as API_KEY=[redacted] unchanged.
    for pattern in (SECRET_PATTERNS[2], SECRET_PATTERNS[0], SECRET_PATTERNS[1]):
        redacted = pattern.sub(lambda match: _redact_match(match, replacement), redacted)
    return redacted.replace(_REDACTION_SENTINEL, replacement)


def _redact_match(match: re.Match[str], replacement: str) -> str:
    matched = match.group(0)
    if _REDACTION_SENTINEL in matched:
        return matched
    if matched.strip(" \t\r\n'\"").casefold() == replacement.casefold():
        return matched
    assignment = re.search(r"(?i)([A-Za-z_][A-Za-z0-9_-]*)\s*[:=]", matched)
    if assignment and matched[assignment.end():].strip().strip("'\"").casefold() == replacement.casefold():
        return matched
    return replacement


def redaction_placeholder_would_replace_secret(original: str, proposed: str) -> bool:
    """Return whether a proposed file would write our placeholder over a secret.

    This deliberately returns only a boolean.  It never returns the matched
    value, so callers can use it in validation without putting secret material
    into errors, diffs, logs, or persisted metadata.  A literal placeholder in
    the original file is not treated as a secret and remains editable.
    """

    for pattern in SECRET_PATTERNS:
        for match in pattern.finditer(original):
            matched = match.group(0)
            if matched.strip(" \t\r\n'\"").casefold() == REDACTION_PLACEHOLDER:
                continue
            line_start = original.rfind("\n", 0, match.start()) + 1
            line_end = original.find("\n", match.end())
            if line_end < 0:
                line_end = len(original)
            line = original[line_start:line_end]
            relative_start = match.start() - line_start
            relative_end = match.end() - line_start

            # Assignment-style matches include the key name in the secret
            # match. Require that same key assignment to contain the literal
            # placeholder in the proposed line; this avoids treating an
            # unrelated placeholder elsewhere in the file as a collision.
            assignment = re.search(r"(?i)([A-Za-z_][A-Za-z0-9_-]*)\s*[:=]", matched)
            if assignment:
                key = assignment.group(1)
                value_part = matched[assignment.end():].strip().strip("'\"")
                if value_part.casefold() == REDACTION_PLACEHOLDER:
                    continue
                key_pattern = re.compile(
                    rf"(?i)\b{re.escape(key)}\s*[:=]\s*['\"]?{re.escape(REDACTION_PLACEHOLDER)}['\"]?"
                )
                if key_pattern.search(proposed):
                    return True
                continue

            proposed_lines = proposed.splitlines()
            original_line = line
            if REDACTION_PLACEHOLDER not in original_line and any(
                REDACTION_PLACEHOLDER in candidate for candidate in proposed_lines
            ):
                # Standalone provider tokens/private-key material have no
                # assignment key. A placeholder on the corresponding line is
                # conservative and safe; it still never exposes the original.
                redacted_line = (
                    original_line[:relative_start]
                    + REDACTION_PLACEHOLDER
                    + original_line[relative_end:]
                )
                if redacted_line in proposed_lines or len(proposed_lines) == len(original.splitlines()):
                    return True
    return False


def _headers(scope: dict[str, Any]) -> dict[str, str]:
    return {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers", [])}


def _protocols(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


class LocalSessionMiddleware:
    """Protect local API and WebSocket operations with an in-memory token."""

    def __init__(self, app: Any, *, session_token: str, allowed_origins: Iterable[str] = DEFAULT_ALLOWED_ORIGINS):
        self.app = app
        self.session_token = session_token
        self.allowed_origins = frozenset(allowed_origins)
        self._model_requests: dict[str, deque[float]] = defaultdict(deque)
        self.model_requests_per_minute = 30

    def _origin_allowed(self, origin: str | None) -> bool:
        return origin is None or origin in self.allowed_origins

    @staticmethod
    def _protected(path: str) -> bool:
        if path in {"/api/v1/session", "/api/v1/development/health", "/health"}:
            return False
        return path.startswith("/api/v1/")

    def _valid_token(self, value: str | None) -> bool:
        return bool(value) and hmac.compare_digest(value, self.session_token)

    def _rate_limited(self, key: str, now: float) -> bool:
        requests = self._model_requests[key]
        while requests and now - requests[0] >= 60:
            requests.popleft()
        if len(requests) >= self.model_requests_per_minute:
            return True
        requests.append(now)
        return False

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        headers = _headers(scope)
        origin = headers.get("origin")
        # Same-origin browser GETs do not include an Origin header. The session
        # endpoint still rejects explicit unknown/null origins, but must allow
        # the header-less request used by the browser bootstrap.
        origin_rejected = path == "/api/v1/session" and origin is not None and origin not in self.allowed_origins
        origin_rejected = origin_rejected or (path.startswith("/api/") and origin is not None and (origin == "null" or not self._origin_allowed(origin)))
        if origin_rejected:
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 1008, "reason": "Origin is not allowed"})
            else:
                body = json.dumps({"detail": "Origin is not allowed"}).encode("utf-8")
                await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
            return

        if scope_type == "http":
            if scope.get("method") == "OPTIONS" or not self._protected(path):
                await self.app(scope, receive, send)
                return
            if not self._valid_token(headers.get("x-development-token")):
                body = b'{"detail":"Development session authentication required"}'
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
            model_route = path in {"/api/v1/models/test", "/api/v1/development/chat", "/api/v1/development/edit/propose", "/api/v1/development/agent/start"} or (path.startswith("/api/v1/development/agent/") and path.endswith("/debug/retry"))
            if model_route and self._rate_limited(headers.get("x-development-token", ""), time.monotonic()):
                body = b'{"detail":"Model request rate limit exceeded"}'
                await send({"type": "http.response.start", "status": 429, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"retry-after", b"60")]})
                await send({"type": "http.response.body", "body": body})
                return
            await self.app(scope, receive, send)
            return

        if not self._protected(path):
            await self.app(scope, receive, send)
            return
        token = headers.get("x-development-token")
        subprotocol = None
        if not self._valid_token(token):
            for candidate in _protocols(headers.get("sec-websocket-protocol")):
                if self._valid_token(candidate):
                    token = candidate
                    subprotocol = candidate
                    break
        if not self._valid_token(token):
            await send({"type": "websocket.close", "code": 1008, "reason": "Development session authentication required"})
            return
        if subprotocol:
            scope["mantis.auth_subprotocol"] = subprotocol
        await self.app(scope, receive, send)

