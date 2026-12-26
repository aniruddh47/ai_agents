from datetime import datetime, timezone

from backend.agents.development.schemas import Conversation, ConversationMessage
from backend.services.diagnostics_service import DiagnosticsService
from backend.services.history_service import HistoryService
from backend.services.postgres_services import PostgresConversationService
from backend.services.workspace_service import WorkspaceService


def test_history_records_and_restores_a_safe_file(tmp_path):
    (tmp_path / "main.py").write_text("one\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    history = HistoryService(workspace, tmp_path / "history")
    record = history.record(workspace_id, "main.py", "one\n")
    (tmp_path / "main.py").write_text("two\n", encoding="utf-8")
    history.restore(workspace_id, record["version_id"])
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "one\n"


def test_diagnostics_redacts_sensitive_values(tmp_path):
    service = DiagnosticsService(tmp_path / "diagnostics.log")
    service.log("error", "groq_api_key=gsk_realistic_value request failed")
    entries = service.recent()
    assert "gsk_realistic_value" not in entries[0]["message"]
    assert "<redacted>" in entries[0]["message"]


def test_history_falls_back_when_storage_becomes_unwritable(tmp_path, monkeypatch):
    workspace_root = tmp_path / "workspace"
    workspace_root.mkdir()
    (workspace_root / "main.py").write_text("one\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(workspace_root))
    fallback_root = tmp_path / "fallback-temp"
    monkeypatch.setattr("backend.services.history_service.tempfile.gettempdir", lambda: str(fallback_root))
    history = HistoryService(workspace, tmp_path / "history")
    blocked_storage = tmp_path / "blocked-storage"
    blocked_storage.write_text("not a directory", encoding="utf-8")
    history.storage_path = blocked_storage

    record = history.record(workspace_id, "main.py", "one\n")

    assert record["path"] == "main.py"
    assert history.storage_path == fallback_root / "Mantis" / "history"
    assert history.list(workspace_id, "main.py")[0]["version_id"] == record["version_id"]


def test_postgres_conversation_history_matches_the_chat_history_contract():
    service = object.__new__(PostgresConversationService)
    now = datetime.now(timezone.utc)
    conversation = Conversation(
        conversation_id="conversation",
        title="Test",
        workspace_id="workspace",
        created_at=now,
        updated_at=now,
        messages=[ConversationMessage(role="user", content="Earlier question")],
    )
    service.get = lambda conversation_id: conversation  # type: ignore[method-assign]

    history = service.relevant_messages(
        "conversation",
        "workspace",
        current_message="Current question",
        supplied=[
            {"role": "user", "content": "Earlier question"},
            {"role": "assistant", "content": "Earlier answer"},
            {"role": "user", "content": "Current question"},
        ],
    )

    assert history == [
        {"role": "user", "content": "Earlier question"},
        {"role": "assistant", "content": "Earlier answer"},
    ]
