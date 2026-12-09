from backend.services.diagnostics_service import DiagnosticsService
from backend.services.history_service import HistoryService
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
