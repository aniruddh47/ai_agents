"""Zero-by-default Anthropic spending and token accounting."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from backend.core.config import ModelProfile, Settings
from backend.core.exceptions import ConfigurationError, ProviderError
from backend.core.security import redact_secrets
from backend.core.schemas import TokenUsage


class SpendingBlocked(ProviderError):
    code = "spending_blocked"


@dataclass(frozen=True)
class CostReservation:
    reservation_id: str
    model_id: str
    estimated_cost: Decimal
    session_key: str
    day_key: str
    attempt: int = 1
    started_at: str = ""


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)


class SpendingManager:
    """SQLite-backed atomic reservation ledger shared by API and workers."""

    def __init__(self, settings: Settings, db_path: str | Path | None = None):
        self.settings = settings
        default = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "spending.sqlite3"
        self.db_path = Path(db_path or default)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".spending-write-test"
            probe.touch(exist_ok=True)
            probe.unlink(missing_ok=True)
        except OSError:
            # Sandboxed runners may expose LOCALAPPDATA but deny writes there.
            # Keep the ledger persistent while falling back to the OS temp area.
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "spending.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS spending_ledger (scope TEXT PRIMARY KEY, amount TEXT NOT NULL DEFAULT '0', requests INTEGER NOT NULL DEFAULT 0, failed_requests INTEGER NOT NULL DEFAULT 0)")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS provider_status (
                    provider TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS spending_requests (
                    request_id TEXT PRIMARY KEY,
                    session_key TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    attempt INTEGER NOT NULL DEFAULT 1,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    cache_read_input_tokens INTEGER NOT NULL DEFAULT 0,
                    cache_creation_input_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_usd TEXT NOT NULL DEFAULT '0',
                    estimated_cost_usd TEXT NOT NULL DEFAULT '0',
                    latency_ms REAL,
                    error TEXT
                )"""
            )
            connection.execute("CREATE INDEX IF NOT EXISTS idx_spending_requests_started_at ON spending_requests(started_at)")
            connection.execute("CREATE INDEX IF NOT EXISTS idx_spending_requests_model_id ON spending_requests(model_id)")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def estimate_input_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
        encoder = json.JSONEncoder(ensure_ascii=False, default=str)
        char_count = sum(len(part) for part in encoder.iterencode({"messages": messages, "tools": tools or []}))
        return max(1, (char_count + 3) // 4)

    @staticmethod
    def estimate_cost(profile: ModelProfile, input_tokens: int, output_tokens: int) -> Decimal:
        return _money(
            (Decimal(input_tokens) / Decimal(1_000_000)) * profile.input_price_per_mtok
            + (Decimal(output_tokens) / Decimal(1_000_000)) * profile.output_price_per_mtok
        )

    @staticmethod
    def estimate_actual_cost(profile: ModelProfile, usage: TokenUsage) -> Decimal:
        """Price disjoint Anthropic cache/input token classes once each."""
        regular = max(0, int(usage.prompt_tokens or 0))
        created = max(0, int(usage.cache_creation_input_tokens or 0))
        read = max(0, int(usage.cache_read_input_tokens or 0))
        output = max(0, int(usage.completion_tokens or 0))
        return _money(
            Decimal(regular) / Decimal(1_000_000) * profile.input_price_per_mtok
            + Decimal(created) / Decimal(1_000_000) * profile.cache_creation_price_per_mtok
            + Decimal(read) / Decimal(1_000_000) * profile.cache_read_price_per_mtok
            + Decimal(output) / Decimal(1_000_000) * profile.output_price_per_mtok
        )

    def _limits(self) -> dict[str, Decimal]:
        return {
            "request": self.settings.anthropic_max_request_cost_usd,
            "session": self.settings.anthropic_max_session_cost_usd,
            "daily": self.settings.anthropic_max_daily_cost_usd,
            "total": self.settings.anthropic_max_total_cost_usd,
        }

    def reserve(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        session_key: str = "default",
        attempt: int = 1,
    ) -> CostReservation:
        if not self.settings.anthropic_live_calls_enabled:
            raise SpendingBlocked("Anthropic live calls are disabled", code="live_calls_disabled", category="budget")
        if not self.settings.anthropic_api_key:
            raise SpendingBlocked("Anthropic credentials are not configured", code="missing_api_key", category="auth")
        if not profile.input_price_per_mtok or not profile.output_price_per_mtok:
            raise ConfigurationError(f"Pricing is unknown for model {profile.model_id}")
        input_tokens = self.estimate_input_tokens(messages, tools)
        # Reserve one bounded output window before the request. Reconciliation
        # replaces this reservation with actual usage after the response.
        estimated = self.estimate_cost(profile, input_tokens, min(profile.max_output_tokens, 8_192))
        limits = self._limits()
        if limits["request"] <= 0 or limits["session"] <= 0 or limits["daily"] <= 0 or limits["total"] <= 0:
            raise SpendingBlocked("Anthropic spending authorization is zero", code="zero_spending_authorization", category="budget")
        if estimated > limits["request"]:
            raise SpendingBlocked("Estimated request cost exceeds the request budget", code="request_budget_exceeded", category="budget")
        now = datetime.now(timezone.utc)
        started_at = now.isoformat()
        day_key = now.date().isoformat()
        scopes = ["total", f"daily:{day_key}", f"session:{session_key}"]
        reservation_id = uuid.uuid4().hex
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                rows = {row["scope"]: Decimal(row["amount"]) for row in connection.execute("SELECT scope, amount FROM spending_ledger WHERE scope IN (?, ?, ?)", scopes).fetchall()}
                for scope in scopes:
                    current = rows.get(scope, Decimal("0"))
                    limit = limits["total"] if scope == "total" else limits["daily"] if scope.startswith("daily:") else limits["session"]
                    if current + estimated > limit:
                        raise SpendingBlocked(f"Spending budget exhausted for {scope}", code="budget_exhausted", category="budget")
                for scope in scopes:
                    current = rows.get(scope, Decimal("0"))
                    connection.execute(
                        "INSERT INTO spending_ledger(scope, amount, requests, failed_requests) VALUES (?, ?, 1, 0) "
                        "ON CONFLICT(scope) DO UPDATE SET amount=?, requests=requests+1",
                        (scope, str(_money(current + estimated)), str(_money(current + estimated))),
                    )
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO spending_requests
                (request_id, session_key, model_id, status, started_at, attempt, estimated_cost_usd)
                VALUES (?, ?, ?, 'pending', ?, ?, ?)""",
                (reservation_id, session_key, profile.model_id, started_at, max(1, int(attempt)), str(estimated)),
            )
        return CostReservation(reservation_id, profile.model_id, estimated, session_key, day_key, max(1, int(attempt)), started_at)

    def reconcile(
        self,
        reservation: CostReservation,
        profile: ModelProfile,
        usage: TokenUsage | None,
        *,
        failed: bool = False,
        latency_ms: float | None = None,
        error: str | None = None,
    ) -> Decimal:
        actual = self.estimate_actual_cost(profile, usage or TokenUsage())
        delta = actual - reservation.estimated_cost
        scopes = ["total", f"daily:{reservation.day_key}", f"session:{reservation.session_key}"]
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                for scope in scopes:
                    row = connection.execute("SELECT amount FROM spending_ledger WHERE scope=?", (scope,)).fetchone()
                    current = Decimal(str(row["amount"])) if row else Decimal("0")
                    connection.execute("UPDATE spending_ledger SET amount=? WHERE scope=?", (str(_money(current + delta)), scope))
                    if failed:
                        connection.execute("UPDATE spending_ledger SET failed_requests=failed_requests+1 WHERE scope=?", (scope,))
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        usage = usage or TokenUsage()
        with self._lock, self._connect() as connection:
            connection.execute(
                """UPDATE spending_requests
                SET status=?, finished_at=?, input_tokens=?, output_tokens=?, total_tokens=?,
                    cache_read_input_tokens=?, cache_creation_input_tokens=?, cost_usd=?,
                    latency_ms=?, error=?
                WHERE request_id=?""",
                (
                    "failed" if failed else "succeeded",
                    datetime.now(timezone.utc).isoformat(),
                    int(usage.prompt_tokens or 0),
                    int(usage.completion_tokens or 0),
                    int(usage.total_tokens or 0),
                    int(usage.cache_read_input_tokens or 0),
                    int(usage.cache_creation_input_tokens or 0),
                    str(actual),
                    max(0.0, float(latency_ms)) if latency_ms is not None else None,
                    redact_secrets(str(error))[:500] if error else None,
                    reservation.reservation_id,
                ),
            )
        return _money(actual)

    def record_provider_metadata(self, provider: str, model_id: str, metadata: dict[str, Any]) -> None:
        """Persist provider telemetry returned by the last successful request."""
        if not metadata:
            return
        payload = {"provider": provider, "model_id": model_id, **metadata}
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO provider_status(provider, payload, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET payload=?, updated_at=?""",
                (
                    provider,
                    json.dumps(payload, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat(),
                    json.dumps(payload, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def snapshot(self, *, session_key: str = "default") -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        day_key = now.date().isoformat()
        month_key = now.strftime("%Y-%m")
        scopes = ["total", f"daily:{day_key}", f"session:{session_key}"]
        with self._connect() as connection:
            rows = {row["scope"]: row for row in connection.execute("SELECT * FROM spending_ledger WHERE scope IN (?, ?, ?)", scopes).fetchall()}
            provider_status_rows = connection.execute("SELECT provider, payload, updated_at FROM provider_status").fetchall()
        limits = self._limits()
        with self._connect() as connection:
            total_row = connection.execute("SELECT requests, failed_requests FROM spending_ledger WHERE scope='total'").fetchone()
            aggregate = connection.execute(
                """SELECT
                    COALESCE(SUM(input_tokens), 0) AS input_tokens,
                    COALESCE(SUM(output_tokens), 0) AS output_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(cache_read_input_tokens), 0) AS cache_read_input_tokens,
                    COALESCE(SUM(cache_creation_input_tokens), 0) AS cache_creation_input_tokens,
                    COALESCE(AVG(CASE WHEN status='succeeded' THEN latency_ms END), 0) AS average_latency_ms
                    FROM spending_requests"""
            ).fetchone()
            model_rows = connection.execute(
                """SELECT model_id, COUNT(*) AS requests,
                    SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS successful_requests,
                    SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed_requests,
                    COALESCE(SUM(input_tokens), 0) AS input_tokens,
                    COALESCE(SUM(output_tokens), 0) AS output_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(cost_usd), 0) AS cost_usd
                    FROM spending_requests GROUP BY model_id ORDER BY cost_usd DESC, model_id"""
            ).fetchall()
            history_rows = connection.execute(
                """SELECT request_id, model_id, status, started_at, finished_at, attempt,
                    session_key,
                    input_tokens, output_tokens, total_tokens, cache_read_input_tokens,
                    cache_creation_input_tokens, cost_usd, latency_ms, error
                    FROM spending_requests ORDER BY started_at DESC LIMIT 50"""
            ).fetchall()
            daily_rows = connection.execute(
                """SELECT substr(started_at, 1, 10) AS day, COUNT(*) AS requests,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens, COALESCE(SUM(cost_usd), 0) AS cost_usd
                    FROM spending_requests GROUP BY day ORDER BY day DESC LIMIT 30"""
            ).fetchall()
            period_rows = connection.execute(
                """SELECT
                    COALESCE(SUM(CASE WHEN session_key = ? THEN input_tokens ELSE 0 END), 0) AS session_input_tokens,
                    COALESCE(SUM(CASE WHEN session_key = ? THEN output_tokens ELSE 0 END), 0) AS session_output_tokens,
                    COALESCE(SUM(CASE WHEN session_key = ? THEN total_tokens ELSE 0 END), 0) AS session_total_tokens,
                    COALESCE(SUM(CASE WHEN session_key = ? THEN cache_read_input_tokens ELSE 0 END), 0) AS session_cache_read_input_tokens,
                    COALESCE(SUM(CASE WHEN session_key = ? THEN cache_creation_input_tokens ELSE 0 END), 0) AS session_cache_creation_input_tokens,
                    COALESCE(SUM(CASE WHEN session_key = ? THEN cost_usd ELSE 0 END), 0) AS session_cost_usd,
                    COALESCE(SUM(CASE WHEN session_key = ? THEN 1 ELSE 0 END), 0) AS session_requests,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 10) = ? THEN input_tokens ELSE 0 END), 0) AS today_input_tokens,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 10) = ? THEN output_tokens ELSE 0 END), 0) AS today_output_tokens,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 10) = ? THEN total_tokens ELSE 0 END), 0) AS today_total_tokens,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 10) = ? THEN cost_usd ELSE 0 END), 0) AS today_cost_usd,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 10) = ? THEN 1 ELSE 0 END), 0) AS today_requests,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 7) = ? THEN input_tokens ELSE 0 END), 0) AS month_input_tokens,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 7) = ? THEN output_tokens ELSE 0 END), 0) AS month_output_tokens,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 7) = ? THEN total_tokens ELSE 0 END), 0) AS month_total_tokens,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 7) = ? THEN cost_usd ELSE 0 END), 0) AS month_cost_usd,
                    COALESCE(SUM(CASE WHEN substr(started_at, 1, 7) = ? THEN 1 ELSE 0 END), 0) AS month_requests
                    FROM spending_requests""",
                (session_key, session_key, session_key, session_key, session_key, session_key, session_key,
                 day_key, day_key, day_key, day_key, day_key,
                 month_key, month_key, month_key, month_key, month_key),
            ).fetchone()
            pending = connection.execute(
                "SELECT COALESCE(SUM(estimated_cost_usd), 0) AS reserved_cost_usd FROM spending_requests WHERE status='pending'"
            ).fetchone()
            reconciled = connection.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) AS reconciled_cost_usd FROM spending_requests WHERE status IN ('succeeded', 'failed')"
            ).fetchone()
        total_cost = Decimal(rows.get(scopes[0], {"amount": "0"})["amount"])
        purchased_reference = self.settings.purchased_credit_reference_usd
        total_requests = int(total_row["requests"] if total_row else 0)
        failed_requests = int(total_row["failed_requests"] if total_row else 0)
        model_usage = [dict(row) | {"cost_usd": str(_money(Decimal(str(row["cost_usd"]))))} for row in model_rows]
        tracked_cost = sum((Decimal(str(row["cost_usd"])) for row in model_rows), Decimal("0"))
        legacy_cost = max(Decimal("0"), total_cost - tracked_cost)
        if legacy_cost > 0:
            model_usage.append({
                "model_id": "legacy-recorded",
                "requests": max(0, total_requests - len(history_rows)),
                "successful_requests": max(0, total_requests - failed_requests - sum(int(row["successful_requests"] or 0) for row in model_rows)),
                "failed_requests": max(0, failed_requests - sum(int(row["failed_requests"] or 0) for row in model_rows)),
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "cost_usd": str(_money(legacy_cost)),
            })
        daily_usage = [dict(row) | {"cost_usd": str(_money(Decimal(str(row["cost_usd"]))))} for row in daily_rows]
        tracked_daily_cost = sum((Decimal(str(row["cost_usd"])) for row in daily_rows if row["day"] == day_key), Decimal("0"))
        daily_cost = Decimal(rows.get(scopes[1], {"amount": "0"})["amount"])
        legacy_daily_cost = max(Decimal("0"), daily_cost - tracked_daily_cost)
        provider_status: dict[str, Any] = {}
        for row in provider_status_rows:
            try:
                payload = json.loads(row["payload"])
            except (TypeError, json.JSONDecodeError):
                payload = {}
            if isinstance(payload, dict):
                payload["updated_at"] = row["updated_at"]
                provider_status[str(row["provider"])] = payload
        if legacy_daily_cost > 0:
            daily_usage.append({"day": day_key, "requests": max(0, total_requests - len(history_rows)), "total_tokens": 0, "cost_usd": str(_money(legacy_daily_cost))})
        return {
            "authorized": bool(self.settings.anthropic_live_calls_enabled and all(value > 0 for value in limits.values())),
            "live_calls_enabled": self.settings.anthropic_live_calls_enabled,
            "session_cost_usd": str(_money(Decimal(rows.get(scopes[2], {"amount": "0"})["amount"]))),
            "daily_cost_usd": str(_money(Decimal(rows.get(scopes[1], {"amount": "0"})["amount"]))),
            "total_cost_usd": str(_money(total_cost)),
            "limits_usd": {key: str(value) for key, value in limits.items()},
            "credentials_configured": bool(self.settings.anthropic_api_key),
            "connection_status": "configured" if self.settings.anthropic_live_calls_enabled and self.settings.anthropic_api_key else "disabled",
            "active_model_profile": self.settings.development_agent_model,
            "total_requests": total_requests,
            "successful_requests": max(0, total_requests - failed_requests),
            "failed_requests": failed_requests,
            "input_tokens": int(aggregate["input_tokens"] if aggregate else 0),
            "output_tokens": int(aggregate["output_tokens"] if aggregate else 0),
            "total_tokens": int(aggregate["total_tokens"] if aggregate else 0),
            "cache_read_input_tokens": int(aggregate["cache_read_input_tokens"] if aggregate else 0),
            "cache_creation_input_tokens": int(aggregate["cache_creation_input_tokens"] if aggregate else 0),
            "average_latency_ms": round(float(aggregate["average_latency_ms"] if aggregate else 0), 2),
            "remaining_demo_budget_usd": str(_money(max(Decimal("0"), limits["total"] - total_cost))),
            "provider_balance_available": False,
            "purchased_credit_reference_usd": str(_money(purchased_reference)) if purchased_reference is not None else None,
            "estimated_remaining_purchased_credits_usd": str(_money(max(Decimal("0"), purchased_reference - total_cost))) if purchased_reference is not None else None,
            "reserved_cost_usd": str(_money(Decimal(str(pending["reserved_cost_usd"] if pending else 0)))),
            "reconciled_cost_usd": str(_money(Decimal(str(reconciled["reconciled_cost_usd"] if reconciled else 0)))),
            "session_usage": {
                "requests": int(period_rows["session_requests"] if period_rows else 0),
                "input_tokens": int(period_rows["session_input_tokens"] if period_rows else 0),
                "output_tokens": int(period_rows["session_output_tokens"] if period_rows else 0),
                "total_tokens": int(period_rows["session_total_tokens"] if period_rows else 0),
                "cache_read_input_tokens": int(period_rows["session_cache_read_input_tokens"] if period_rows else 0),
                "cache_creation_input_tokens": int(period_rows["session_cache_creation_input_tokens"] if period_rows else 0),
                "cost_usd": str(_money(Decimal(str(period_rows["session_cost_usd"] if period_rows else 0)))),
            },
            "today_usage": {
                "requests": int(period_rows["today_requests"] if period_rows else 0),
                "input_tokens": int(period_rows["today_input_tokens"] if period_rows else 0),
                "output_tokens": int(period_rows["today_output_tokens"] if period_rows else 0),
                "total_tokens": int(period_rows["today_total_tokens"] if period_rows else 0),
                "cost_usd": str(_money(Decimal(str(period_rows["today_cost_usd"] if period_rows else 0)))),
            },
            "month_usage": {
                "requests": int(period_rows["month_requests"] if period_rows else 0),
                "input_tokens": int(period_rows["month_input_tokens"] if period_rows else 0),
                "output_tokens": int(period_rows["month_output_tokens"] if period_rows else 0),
                "total_tokens": int(period_rows["month_total_tokens"] if period_rows else 0),
                "cost_usd": str(_money(Decimal(str(period_rows["month_cost_usd"] if period_rows else 0)))),
            },
            "model_usage": model_usage,
            "request_history": [dict(row) for row in history_rows],
            "daily_usage": daily_usage,
            "provider_status": provider_status,
        }
