from backend.core.config import Settings
from backend.providers.mock_provider import MockProvider
from backend.main import create_app


def test_explicit_offline_mode_uses_mock_provider_without_live_calls(monkeypatch, tmp_path):
    monkeypatch.setenv("MANTIS_OFFLINE_MODE", "1")
    settings = Settings(
        anthropic_live_calls_enabled=False,
        allow_paid_models=False,
        anthropic_max_request_cost_usd=0,
        anthropic_max_session_cost_usd=0,
        anthropic_max_daily_cost_usd=0,
        anthropic_max_total_cost_usd=0,
    )
    app = create_app(
        settings=settings,
        conversation_db_path=tmp_path / "conversations.sqlite3",
        run_db_path=tmp_path / "runs.sqlite3",
        history_storage_path=tmp_path / "history",
        diagnostics_path=tmp_path / "diagnostics.jsonl",
        memory_db_path=tmp_path / "memory.sqlite3",
        code_index_db_path=tmp_path / "index.sqlite3",
        extensions_db_path=tmp_path / "extensions.sqlite3",
        project_memory_db_path=tmp_path / "project-memory.sqlite3",
        agent_insights_db_path=tmp_path / "agent-insights.sqlite3",
        usage_db_path=tmp_path / "usage.sqlite3",
    )
    assert app.state.gateway.provider_name == "mock"
    assert app.state.gateway.is_live_provider is False
    assert isinstance(app.state.gateway.provider, MockProvider)
