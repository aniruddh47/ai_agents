from backend.core.config import Settings, get_model_catalog
from backend.core.schemas import TokenUsage
from backend.services.spending_manager import SpendingManager


def test_spending_snapshot_contains_persistent_usage_dashboard(tmp_path):
    settings = Settings(
        anthropic_api_key="test-key",
        anthropic_live_calls_enabled=True,
        anthropic_max_request_cost_usd=0.10,
        anthropic_max_session_cost_usd=0.50,
        anthropic_max_daily_cost_usd=0.50,
        anthropic_max_total_cost_usd=0.50,
        development_agent_model="sonnet",
    )
    manager = SpendingManager(settings, tmp_path / "spending.sqlite3")
    profile = get_model_catalog().profile("sonnet")
    manager.record_provider_metadata("anthropic", profile.model_id, {"rate_limits": {"anthropic-ratelimit-requests-remaining": "99"}})

    reservation = manager.reserve(profile, [{"role": "user", "content": "hello"}], None, attempt=1)
    manager.reconcile(
        reservation,
        profile,
        TokenUsage(prompt_tokens=120, completion_tokens=30, total_tokens=150, cache_read_input_tokens=4),
        latency_ms=42.5,
    )
    failed = manager.reserve(profile, [{"role": "user", "content": "retry"}], None, attempt=2)
    manager.reconcile(failed, profile, None, failed=True, latency_ms=10, error="temporary provider failure")

    snapshot = manager.snapshot()
    assert snapshot["total_requests"] == 2
    assert snapshot["successful_requests"] == 1
    assert snapshot["failed_requests"] == 1
    assert snapshot["input_tokens"] == 120
    assert snapshot["output_tokens"] == 30
    assert snapshot["total_tokens"] == 150
    assert snapshot["model_usage"][0]["model_id"] == "claude-sonnet-5-5"
    assert len(snapshot["request_history"]) == 2
    assert snapshot["request_history"][0]["status"] in {"failed", "succeeded"}
    assert snapshot["remaining_demo_budget_usd"] != "0.50000000"
    assert snapshot["provider_balance_available"] is False
    assert snapshot["estimated_remaining_purchased_credits_usd"] is None
    assert snapshot["purchased_credit_reference_usd"] is None
    assert snapshot["session_usage"]["total_tokens"] == 150
    assert snapshot["today_usage"]["total_tokens"] == 150
    assert snapshot["month_usage"]["total_tokens"] == 150
    assert snapshot["provider_status"]["anthropic"]["rate_limits"]["anthropic-ratelimit-requests-remaining"] == "99"

