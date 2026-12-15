"""Local Anthropic usage ledger, cost estimates, and spend budget settings."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any


class UsageService:
    def __init__(self, path: str | Path | None = None, *, pricing: dict[str, dict[str, float]] | None = None, daily_limit: float = 0, monthly_limit: float = 0, warning_percent: int = 80):
        root = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "Mantis"
        self.path = Path(path) if path else root / "usage.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.pricing = pricing or {}
        self.lock = RLock()
        self._initialize(daily_limit, monthly_limit, warning_percent)

    def _connect(self):
        try:
            connection = sqlite3.connect(self.path)
        except sqlite3.OperationalError:
            if str(self.path).startswith(tempfile.gettempdir()):
                raise
            fallback = Path(tempfile.gettempdir()) / "Mantis" / "usage.sqlite3"
            fallback.parent.mkdir(parents=True, exist_ok=True)
            self.path = fallback
            connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self, daily: float, monthly: float, warning: int):
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS usage_events (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, model TEXT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, cache_creation_tokens INTEGER NOT NULL, cache_read_tokens INTEGER NOT NULL, cost_usd REAL NOT NULL, cache_savings_usd REAL NOT NULL, api_calls INTEGER NOT NULL, cache_hits INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS usage_budget (id INTEGER PRIMARY KEY CHECK(id=1), daily_limit REAL NOT NULL, monthly_limit REAL NOT NULL, warning_percent INTEGER NOT NULL)")
            db.execute("INSERT OR IGNORE INTO usage_budget VALUES (1, ?, ?, ?)", (daily, monthly, warning))

    def estimate(self, model: str, input_tokens: int, output_tokens: int, cache_creation: int = 0, cache_read: int = 0) -> tuple[float, float]:
        rates = self.pricing.get(model, {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0})
        cost = (input_tokens * rates.get("input", 0) + output_tokens * rates.get("output", 0) + cache_creation * rates.get("cache_write", rates.get("input", 0)) + cache_read * rates.get("cache_read", rates.get("input", 0))) / 1_000_000
        savings = max(0.0, (cache_creation + cache_read) * rates.get("input", 0) / 1_000_000 - (cache_creation * rates.get("cache_write", rates.get("input", 0)) + cache_read * rates.get("cache_read", rates.get("input", 0))) / 1_000_000)
        return round(cost, 8), round(savings, 8)

    def record(self, model: str, *, input_tokens: int, output_tokens: int, cache_creation_tokens: int = 0, cache_read_tokens: int = 0, api_call: bool = True, cache_hit: bool = False):
        cost, savings = self.estimate(model, input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens)
        with self.lock, self._connect() as db:
            db.execute("INSERT INTO usage_events(created_at,model,input_tokens,output_tokens,cache_creation_tokens,cache_read_tokens,cost_usd,cache_savings_usd,api_calls,cache_hits) VALUES(?,?,?,?,?,?,?,?,?,?)", (datetime.now(timezone.utc).isoformat(), model, input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens, cost, savings, int(api_call), int(cache_hit)))

    def budget(self) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT daily_limit,monthly_limit,warning_percent FROM usage_budget WHERE id=1").fetchone()
        return dict(row)

    def update_budget(self, daily_limit: float, monthly_limit: float, warning_percent: int) -> dict[str, Any]:
        with self.lock, self._connect() as db:
            db.execute("UPDATE usage_budget SET daily_limit=?,monthly_limit=?,warning_percent=? WHERE id=1", (daily_limit, monthly_limit, warning_percent))
        return self.budget()

    def summary(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        month = now.strftime("%Y-%m")
        with self._connect() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM usage_events ORDER BY id DESC LIMIT 10000")]
        def aggregate(events):
            return {key: round(sum(float(event[key]) for event in events), 8) if key.endswith("usd") else sum(int(event[key]) for event in events) for key in ("api_calls", "cache_hits", "input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens", "cost_usd", "cache_savings_usd")}
        daily = [row for row in rows if row["created_at"][:10] == day]
        monthly = [row for row in rows if row["created_at"][:7] == month]
        by_model: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = by_model.setdefault(row["model"], {"model": row["model"], **aggregate([])})
            totals = aggregate([row])
            for key, value in totals.items():
                item[key] += value
        budget = self.budget()
        current = aggregate(daily)
        month_totals = aggregate(monthly)
        return {"today": current, "month": month_totals, "all_time": aggregate(rows), "models": list(by_model.values()), "budget": budget,
                "daily_warning": bool(budget["daily_limit"] and current["cost_usd"] >= budget["daily_limit"] * budget["warning_percent"] / 100),
                "monthly_warning": bool(budget["monthly_limit"] and month_totals["cost_usd"] >= budget["monthly_limit"] * budget["warning_percent"] / 100),
                "daily_limit_reached": bool(budget["daily_limit"] and current["cost_usd"] >= budget["daily_limit"]),
                "monthly_limit_reached": bool(budget["monthly_limit"] and month_totals["cost_usd"] >= budget["monthly_limit"])}
