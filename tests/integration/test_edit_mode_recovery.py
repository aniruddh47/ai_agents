"""Production API-path regression checks for approval-based Edit Mode."""

from fastapi.testclient import TestClient as FastAPITestClient

from backend.core.config import Settings
from backend.core.schemas import ModelResponse, TokenUsage
from backend.main import create_app
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.workspace_service import WorkspaceService
from backend.services.checkpoint_service import CheckpointService, content_hash
from backend.agents.development.schemas import ProposedChange
from backend.services.protected_storage import decode_protected_text, encode_protected_text
from tests.conftest import authorized_client


TestClient = authorized_client


class ProposalGateway:
    def __init__(self, changes):
        self.changes = changes
        self.calls = 0

    async def complete(self, messages, **kwargs):
        self.calls += 1
        return ModelResponse(
            model_used="offline-fixture",
            content="offline proposal",
            structured_data={"summary": "Offline fixture proposal", "changes": self.changes},
            usage=TokenUsage(prompt_tokens=4, completion_tokens=3, total_tokens=7),
            latency_ms=0,
        )


def proposal(path="main.py", *, operation="modify", original="old = 1\n", proposed="new = 2\n", **payload):
    change = {"path": path, "change_type": operation, "original_hash": None, "proposed_content": proposed, "explanation": "fixture"}
    gateway = ProposalGateway([change])
    root = payload.pop("root")
    proposal_db = payload.pop("proposal_db", ":memory:")
    conversation_db = payload.pop("conversation_db", None)
    client = TestClient(create_app(settings=Settings(model_max_retries=0), gateway=gateway, checkpoint_storage_path=root.parent / f"{root.name}-checkpoints.json", edit_proposal_db_path=proposal_db, conversation_db_path=conversation_db))
    if operation == "modify":
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(original.encode("utf-8"))
    workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(root)})
    workspace_id = workspace.json()["workspace_id"]
    if payload.get("conversation_id"):
        conversation = client.post("/api/v1/development/conversations", json={"title": "Edit test", "workspace_id": workspace_id})
        payload["conversation_id"] = conversation.json()["conversation_id"]
    data = {"task_id": "edit-test", "workspace_id": workspace_id, "task": "Update the file", **payload}
    response = client.post("/api/v1/development/edit/propose", json=data)
    return client, gateway, root, workspace_id, response


def test_edit_pending_proposal_does_not_mutate_workspace(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    assert response.status_code == 200
    assert response.json()["status"] == "pending"
    assert (root / "main.py").read_text(encoding="utf-8") == "old = 1\n"


def test_edit_rejects_redaction_placeholder_writeback(tmp_path):
    original = "API_KEY = gsk_synthetic_secret_value\n"
    client, _, root, _, response = proposal(
        root=tmp_path,
        original=original,
        proposed="API_KEY = [redacted]\n",
    )
    assert response.status_code == 200
    assert response.json()["changes"][0]["validation_status"] == "invalid"
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409
    assert "gsk_synthetic_secret_value" not in response.text
    assert (root / "main.py").read_text(encoding="utf-8") == original


def test_edit_allows_a_file_that_already_contains_redaction_literal(tmp_path):
    original = "API_KEY = [redacted]\n"
    client, _, root, _, response = proposal(
        root=tmp_path,
        original=original,
        proposed="API_KEY = [redacted]\nNAME = 'safe'\n",
    )
    assert response.status_code == 200
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 200
    assert (root / "main.py").read_text(encoding="utf-8") == "API_KEY = [redacted]\nNAME = 'safe'\n"


def test_edit_never_keeps_a_real_secret_in_proposal_metadata(tmp_path):
    client, _, _, _, response = proposal(
        root=tmp_path,
        original="safe = 1\n",
        proposed="API_KEY = gsk_synthetic_secret_value\n",
    )
    body = response.json()
    assert response.status_code == 200
    assert body["changes"][0]["validation_status"] == "invalid"
    assert "gsk_synthetic_secret_value" not in response.text
    assert "gsk_synthetic_secret_value" not in client.get(
        "/api/v1/development/edit/edit-test",
        params={"workspace_id": body["workspace_id"]},
    ).text


def test_edit_with_literal_placeholder_and_real_secret_blocks_only_secret_writeback(tmp_path):
    original = "LABEL = '[redacted]'\nAPI_KEY = gsk_synthetic_secret_value\nVALUE = 1\n"
    proposed = "LABEL = '[redacted]'\nAPI_KEY = [redacted]\nVALUE = 2\n"
    client, _, root, _, response = proposal(root=tmp_path, original=original, proposed=proposed)
    assert response.status_code == 200
    assert response.json()["changes"][0]["validation_status"] == "invalid"
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409
    assert (root / "main.py").read_text(encoding="utf-8") == original


def test_create_apply_exact_content_and_undo(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path, path="src/new.py", operation="create", proposed="print('✓')\n")
    assert response.status_code == 200 and not (root / "src/new.py").exists()
    applied = client.post("/api/v1/development/edit/edit-test/apply", json={"proposal_id": response.json()["change_set_id"]})
    assert applied.status_code == 200 and (root / "src/new.py").read_text(encoding="utf-8") == "print('✓')\n"
    assert client.post("/api/v1/development/edit/edit-test/undo", json={}).status_code == 200
    assert not (root / "src/new.py").exists()


def test_reject_leaves_file_unchanged(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    rejected = client.post("/api/v1/development/edit/edit-test/reject", json={"proposal_id": response.json()["change_set_id"]})
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert (root / "main.py").read_text(encoding="utf-8") == "old = 1\n"


def test_approval_rejects_wrong_proposal_id(tmp_path):
    client, _, _, _, response = proposal(root=tmp_path)
    result = client.post("/api/v1/development/edit/edit-test/apply", json={"proposal_id": "wrong"})
    assert response.status_code == 200 and result.status_code == 409


def test_approval_rejects_wrong_workspace_binding(tmp_path):
    client, _, _, _, response = proposal(root=tmp_path)
    result = client.post("/api/v1/development/edit/edit-test/apply", json={"workspace_id": "another-workspace"})
    assert response.status_code == 200 and result.status_code == 403


def test_stale_disk_content_is_preserved(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    (root / "main.py").write_text("user edit\n", encoding="utf-8")
    result = client.post("/api/v1/development/edit/edit-test/apply", json={})
    assert response.status_code == 200 and result.status_code == 409
    assert (root / "main.py").read_text(encoding="utf-8") == "user edit\n"


def test_unsaved_editor_path_blocks_approval(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    result = client.post("/api/v1/development/edit/edit-test/apply", json={"unsaved_paths": ["main.py"]})
    assert response.status_code == 200 and result.status_code == 409
    assert (root / "main.py").read_text(encoding="utf-8") == "old = 1\n"


def test_duplicate_approval_is_rejected(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    assert response.status_code == 200
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 200
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409
    assert (root / "main.py").read_text(encoding="utf-8") == "new = 2\n"


def test_cancel_pending_proposal_is_non_mutating(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    cancelled = client.post("/api/v1/development/edit/edit-test/cancel", json={"proposal_id": response.json()["change_set_id"]})
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "rejected"
    assert (root / "main.py").read_text(encoding="utf-8") == "old = 1\n"


def test_untrusted_workspace_cannot_propose_edits(tmp_path):
    app = create_app(settings=Settings(), gateway=ProposalGateway([]))
    raw = FastAPITestClient(app, headers={"Origin": "http://127.0.0.1:5173", "X-Development-Token": app.state.session_token})
    denied = raw.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path), "trusted": False})
    assert denied.status_code == 403


def test_selection_scope_preserves_surrounding_lines(tmp_path):
    original = "before()\nselected()\nafter()\n"
    client, _, root, _, response = proposal(root=tmp_path, original=original, proposed="before()\nchanged()\nafter()\n", current_file="main.py", current_content=original, selection="selected()\n", selection_start_line=1, selection_end_line=1)
    assert response.status_code == 200
    assert response.json()["changes"][0]["validation_status"] == "valid"


def test_selection_scope_rejects_changes_outside_selection(tmp_path):
    original = "before()\nselected()\nafter()\n"
    client, _, _, _, response = proposal(root=tmp_path, original=original, proposed="changed-before()\nchanged()\nafter()\n", current_file="main.py", current_content=original, selection="selected()\n", selection_start_line=1, selection_end_line=1)
    assert response.status_code == 200
    assert response.json()["changes"][0]["validation_status"] == "invalid"


def test_crlf_and_unicode_survive_apply_and_undo_byte_exactly(tmp_path):
    original = "name = '雪'\r\nprint(name)\r\n"
    client, _, root, _, response = proposal(root=tmp_path, original=original, proposed="name = '月'\r\nprint(name)\r\n")
    assert response.status_code == 200
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 200
    assert (root / "main.py").read_bytes() == "name = '月'\r\nprint(name)\r\n".encode()
    assert client.post("/api/v1/development/edit/edit-test/undo", json={}).status_code == 200
    assert (root / "main.py").read_bytes() == original.encode()


def test_undo_does_not_overwrite_subsequent_user_edit(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 200
    (root / "main.py").write_text("later user change\n", encoding="utf-8")
    undone = client.post("/api/v1/development/edit/edit-test/undo", json={})
    assert response.status_code == 200 and undone.status_code == 409
    assert (root / "main.py").read_text(encoding="utf-8") == "later user change\n"


def test_edit_request_id_cannot_be_replayed_to_replace_proposal(tmp_path):
    client, _, _, _, response = proposal(root=tmp_path)
    replay = client.post("/api/v1/development/edit/propose", json={"task_id": "edit-test", "workspace_id": response.json()["workspace_id"], "task": "Update again"})
    assert response.status_code == 200 and replay.status_code == 409


def test_apply_and_undo_do_not_make_additional_model_calls(tmp_path):
    client, gateway, _, _, response = proposal(root=tmp_path)
    assert response.status_code == 200
    calls_after_proposal = gateway.calls
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 200
    assert client.post("/api/v1/development/edit/edit-test/undo", json={}).status_code == 200
    assert gateway.calls == calls_after_proposal


def test_foreign_workspace_cannot_apply_valid_proposal(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    sibling = tmp_path.parent / f"{tmp_path.name}-other"
    sibling.mkdir()
    foreign = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(sibling)}).json()["workspace_id"]
    result = client.post("/api/v1/development/edit/edit-test/apply", json={"workspace_id": foreign})
    assert response.status_code == 200 and result.status_code == 403
    assert (root / "main.py").read_text(encoding="utf-8") == "old = 1\n"


def test_traversal_proposal_is_invalid_and_not_applied(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path, path="../outside.py", operation="create", proposed="unsafe\n")
    assert response.status_code == 200
    assert response.json()["changes"][0]["validation_status"] == "invalid"
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409
    assert not (tmp_path.parent / "outside.py").exists()


def test_sensitive_path_proposal_is_invalid_and_not_applied(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path, path=".env", operation="create", proposed="TOKEN=secret\n")
    assert response.status_code == 200
    assert response.json()["changes"][0]["validation_status"] == "invalid"
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409
    assert not (root / ".env").exists()


def test_git_internal_and_generated_dependency_paths_are_protected(tmp_path):
    for index, path in enumerate((".git/config", ".venv/pyvenv.cfg", "node_modules/pkg/index.js")):
        root = tmp_path / str(index)
        root.mkdir()
        client, _, root, _, response = proposal(root=root, path=path, operation="create", proposed="blocked\n")
        assert response.status_code == 200
        assert response.json()["changes"][0]["validation_status"] == "invalid"
        assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409
        assert not (root / path).exists()


def test_create_conflict_is_reported_without_overwrite(tmp_path):
    (tmp_path / "new.py").write_text("user-owned\n", encoding="utf-8")
    client, _, root, _, response = proposal(root=tmp_path, path="new.py", operation="create", proposed="proposed\n")
    assert response.status_code == 200
    assert response.json()["changes"][0]["validation_status"] == "invalid"
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409
    assert (root / "new.py").read_text(encoding="utf-8") == "user-owned\n"


def test_selected_scope_requires_a_current_document_snapshot(tmp_path):
    _, _, _, _, response = proposal(root=tmp_path, current_file="main.py", selection="old = 1\n", selection_start_line=0, selection_end_line=0)
    assert response.status_code == 422


def test_proposal_metadata_binds_request_and_conversation(tmp_path):
    client, _, _, workspace_id, response = proposal(root=tmp_path, conversation_id="conversation-a")
    assert response.status_code == 200
    assert response.json()["request_id"] == "edit-test"
    assert response.json()["conversation_id"]
    conversation = client.get(f"/api/v1/development/conversations/{response.json()['conversation_id']}").json()
    assert [message["role"] for message in conversation["messages"]] == ["user", "assistant"]
    listed = client.get("/api/v1/development/edit", params={"workspace_id": workspace_id, "conversation_id": response.json()["conversation_id"]})
    assert listed.status_code == 200 and listed.json()[0]["change_set_id"] == response.json()["change_set_id"]
    by_id = client.get(f"/api/v1/development/edit/{response.json()['task_id']}", params={"workspace_id": workspace_id})
    assert by_id.status_code == 200 and by_id.json()["change_set_id"] == response.json()["change_set_id"]
    foreign = client.get(f"/api/v1/development/edit/{response.json()['task_id']}", params={"workspace_id": "foreign"})
    assert foreign.status_code == 404
    wrong_conversation = client.post("/api/v1/development/edit/edit-test/apply", json={"conversation_id": "conversation-b"})
    assert wrong_conversation.status_code == 403
    assert workspace_id == response.json()["workspace_id"]


def test_mockprovider_calculator_fixture_uses_full_approval_workflow(tmp_path):
    settings = Settings(model_max_retries=0)
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=settings)
    client = TestClient(create_app(settings=settings, gateway=gateway, checkpoint_storage_path=tmp_path.parent / f"{tmp_path.name}-mock-checkpoints.json"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    result = client.post("/api/v1/development/edit/propose", json={"task_id": "calculator", "workspace_id": workspace_id, "task": "Create calculator.py with addition, subtraction, multiplication and division. Handle division by zero."})
    assert result.status_code == 200, result.text
    expected = "def add(a, b):\n    return a + b\n\ndef subtract(a, b):\n    return a - b\n\ndef multiply(a, b):\n    return a * b\n\ndef divide(a, b):\n    if b == 0:\n        raise ZeroDivisionError(\"division by zero\")\n    return a / b\n"
    assert result.json()["model_used"]
    assert result.json()["changes"][0]["proposed_content"] == expected
    assert not (tmp_path / "calculator.py").exists()
    assert client.post("/api/v1/development/edit/calculator/apply", json={"proposal_id": result.json()["change_set_id"]}).status_code == 200
    assert (tmp_path / "calculator.py").read_text(encoding="utf-8") == expected
    assert client.post("/api/v1/development/edit/calculator/undo", json={}).status_code == 200
    assert not (tmp_path / "calculator.py").exists()


def test_pending_proposal_recovers_after_backend_restart_and_applies(tmp_path):
    proposal_db, conversation_db = tmp_path.parent / f"{tmp_path.name}-proposals.sqlite3", tmp_path.parent / f"{tmp_path.name}-conversations.sqlite3"
    checkpoint_db = tmp_path.parent / f"{tmp_path.name}-checkpoints.json"
    client, gateway, root, _, first = proposal(root=tmp_path, conversation_id="conversation", proposal_db=proposal_db, conversation_db=conversation_db)
    assert first.status_code == 200
    calls_after_proposal = gateway.calls
    conversation_id = first.json()["conversation_id"]
    client.close()
    restarted = TestClient(create_app(settings=Settings(), gateway=ProposalGateway([]), edit_proposal_db_path=proposal_db, conversation_db_path=conversation_db, checkpoint_storage_path=checkpoint_db))
    workspace_id = restarted.post("/api/v1/development/workspaces/open", json={"workspace_path": str(root), "trusted": True}).json()["workspace_id"]
    listed = restarted.get("/api/v1/development/edit", params={"workspace_id": workspace_id, "conversation_id": conversation_id})
    assert listed.status_code == 200 and listed.json()[0]["status"] == "pending"
    result = restarted.post("/api/v1/development/edit/edit-test/apply", json={"workspace_id": workspace_id, "conversation_id": conversation_id, "proposal_id": first.json()["change_set_id"]})
    assert result.status_code == 200 and (root / "main.py").read_text() == "new = 2\n"
    assert gateway.calls == calls_after_proposal
    assert restarted.app.state.gateway is not gateway


def test_persisted_proposal_database_does_not_contain_plain_source(tmp_path):
    database = tmp_path.parent / f"{tmp_path.name}-secure-proposals.sqlite3"
    source = "private source marker 9f4a2c"
    client, _, _, _, response = proposal(root=tmp_path, operation="create", path="private.py", proposed=source, proposal_db=database)
    assert response.status_code == 200
    import sqlite3
    with sqlite3.connect(database) as connection:
        stored = connection.execute("SELECT protected_payload FROM edit_proposals").fetchone()[0]
    assert source.encode() not in stored
    assert decode_protected_text(encode_protected_text(source)) == source


def test_proposal_protected_payload_detects_tampering(tmp_path):
    value = encode_protected_text("sensitive source")
    with __import__("pytest").raises(Exception):
        decode_protected_text(value[:-4] + "AAAA")


def test_restored_proposal_is_not_returned_for_other_conversation(tmp_path):
    proposal_db, conversation_db = tmp_path.parent / f"{tmp_path.name}-proposals.sqlite3", tmp_path.parent / f"{tmp_path.name}-conversations.sqlite3"
    client, _, root, workspace_id, response = proposal(root=tmp_path, conversation_id="conversation", proposal_db=proposal_db, conversation_db=conversation_db)
    assert response.status_code == 200
    conversation_id = response.json()["conversation_id"]
    other = client.post("/api/v1/development/conversations", json={"workspace_id": workspace_id, "title": "Other"}).json()["conversation_id"]
    listed = client.get("/api/v1/development/edit", params={"workspace_id": workspace_id, "conversation_id": other})
    assert listed.status_code == 200 and listed.json() == []
    assert client.get("/api/v1/development/edit", params={"workspace_id": workspace_id, "conversation_id": conversation_id}).json()[0]["task_id"] == "edit-test"


def test_pending_proposal_expiry_prevents_approval(tmp_path):
    from datetime import datetime, timedelta, timezone
    proposal_db = tmp_path.parent / f"{tmp_path.name}-expired-proposals.sqlite3"
    client, _, _, _, response = proposal(root=tmp_path, conversation_id="conversation", proposal_db=proposal_db)
    assert response.status_code == 200
    task_id = response.json()["task_id"]
    service = client.app.state.edit_service.proposal_store
    proposal_obj = client.app.state.edit_service.proposals[task_id]
    proposal_obj.created_at = datetime.now(timezone.utc) - timedelta(days=31)
    service.save(proposal_obj, tmp_path)
    client.app.state.edit_service.proposals.clear()
    client.app.state.edit_service.workspace_for_task.clear()
    restored = client.get("/api/v1/development/edit", params={"workspace_id": response.json()["workspace_id"], "conversation_id": response.json()["conversation_id"]})
    assert restored.status_code == 200 and restored.json()[0]["status"] == "conflict"
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409


def test_mixed_multi_file_approval_rejects_remaining_and_undoes_applied(tmp_path):
    (tmp_path / "index.html").write_text("<p>old</p>\n")
    gateway = ProposalGateway([
        {"path": "index.html", "change_type": "modify", "original_hash": None, "proposed_content": "<p>new</p>\n", "explanation": "markup"},
        {"path": "styles.css", "change_type": "create", "original_hash": None, "proposed_content": "p { color: red }\n", "explanation": "style"},
        {"path": "script.js", "change_type": "create", "original_hash": None, "proposed_content": "console.log('ready')\n", "explanation": "script"},
    ])
    client = TestClient(create_app(settings=Settings(), gateway=gateway, checkpoint_storage_path=tmp_path / "checkpoints.json"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    proposal_response = client.post("/api/v1/development/edit/propose", json={"task_id": "three-files", "workspace_id": workspace_id, "task": "Update the demo page"})
    assert proposal_response.status_code == 200
    applied = client.post("/api/v1/development/edit/three-files/apply", json={"paths": ["index.html", "styles.css"]})
    assert applied.status_code == 200 and applied.json()["status"] == "pending"
    rejected = client.post("/api/v1/development/edit/three-files/reject", json={"paths": ["script.js"]})
    assert rejected.status_code == 200 and rejected.json()["status"] == "partial"
    assert not (tmp_path / "script.js").exists()
    undone = client.post("/api/v1/development/edit/three-files/undo", json={})
    assert undone.status_code == 200
    assert (tmp_path / "index.html").read_text() == "<p>old</p>\n"
    assert not (tmp_path / "styles.css").exists() and not (tmp_path / "script.js").exists()


def test_batch_validates_all_files_before_any_mutation(tmp_path):
    (tmp_path / "a.py").write_text("a = 1\n")
    (tmp_path / "b.py").write_text("b = 1\n")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    service = CheckpointService(workspace, tmp_path / "checkpoints.json")
    changes = [
        ProposedChange(path="a.py", change_type="modify", original_hash=content_hash("a = 1\n"), proposed_content="a = 2\n"),
        ProposedChange(path="b.py", change_type="modify", original_hash=content_hash("stale\n"), proposed_content="b = 2\n"),
    ]
    with __import__("pytest").raises(Exception):
        service.apply(workspace_id, changes)
    assert (tmp_path / "a.py").read_text() == "a = 1\n" and (tmp_path / "b.py").read_text() == "b = 1\n"


def test_failure_on_second_file_rolls_back_first(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("a = 1\n")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    service = CheckpointService(workspace, tmp_path / "checkpoints.json")
    original_create = workspace.create_file
    def fail_second(workspace_id_arg, path, content):
        if path == "b.py":
            raise OSError("injected second-file failure")
        return original_create(workspace_id_arg, path, content)
    monkeypatch.setattr(workspace, "create_file", fail_second)
    changes = [
        ProposedChange(path="a.py", change_type="modify", original_hash=content_hash("a = 1\n"), proposed_content="a = 2\n"),
        ProposedChange(path="b.py", change_type="create", proposed_content="b = 2\n"),
    ]
    with __import__("pytest").raises(Exception, match="rollback completed"):
        service.apply(workspace_id, changes)
    assert (tmp_path / "a.py").read_text() == "a = 1\n" and not (tmp_path / "b.py").exists()


def test_rollback_preserves_concurrent_user_change_and_reports_recovery(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("a = 1\n")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    service = CheckpointService(workspace, tmp_path / "checkpoints.json")
    original_create = workspace.create_file
    def concurrent_then_fail(workspace_id_arg, path, content):
        if path == "b.py":
            (tmp_path / "a.py").write_text("user concurrent\n")
            raise OSError("injected failure")
        return original_create(workspace_id_arg, path, content)
    monkeypatch.setattr(workspace, "create_file", concurrent_then_fail)
    changes = [
        ProposedChange(path="a.py", change_type="modify", original_hash=content_hash("a = 1\n"), proposed_content="a = 2\n"),
        ProposedChange(path="b.py", change_type="create", proposed_content="b = 2\n"),
    ]
    with __import__("pytest").raises(Exception, match="rollback was incomplete"):
        service.apply(workspace_id, changes)
    assert (tmp_path / "a.py").read_text() == "user concurrent\n"


def test_checkpoint_undo_after_service_restart(tmp_path):
    (tmp_path / "main.py").write_text("before\n")
    storage = tmp_path / "checkpoints.json"
    first = WorkspaceService()
    first_id, _ = first.open_workspace(str(tmp_path), trusted=True)
    service = CheckpointService(first, storage)
    checkpoint = service.apply(first_id, [ProposedChange(path="main.py", change_type="modify", original_hash=content_hash("before\n"), proposed_content="after\n")])
    second = WorkspaceService()
    second_id, _ = second.open_workspace(str(tmp_path), trusted=True)
    restored = CheckpointService(second, storage)
    restored.undo(checkpoint.checkpoint_id)
    assert (tmp_path / "main.py").read_text() == "before\n"


def test_reopen_untrusted_workspace_requires_explicit_trust(tmp_path):
    proposal_db, conversation_db = tmp_path.parent / f"{tmp_path.name}-proposals.sqlite3", tmp_path.parent / f"{tmp_path.name}-conversations.sqlite3"
    client, _, _, workspace_id, response = proposal(root=tmp_path, conversation_id="conversation", proposal_db=proposal_db, conversation_db=conversation_db)
    assert response.status_code == 200
    raw = FastAPITestClient(client.app, headers={"Origin": "http://127.0.0.1:5173", "X-Development-Token": client.app.state.session_token})
    result = raw.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path), "trusted": False})
    assert result.status_code == 403


def test_file_deleted_before_approval_is_rejected(tmp_path):
    client, _, _, _, response = proposal(root=tmp_path)
    (tmp_path / "main.py").unlink()
    result = client.post("/api/v1/development/edit/edit-test/apply", json={})
    assert response.status_code == 200 and result.status_code == 409 and not (tmp_path / "main.py").exists()


def test_rejected_change_cannot_be_applied_later(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path)
    rejected = client.post("/api/v1/development/edit/edit-test/reject", json={"paths": ["main.py"]})
    replay = client.post("/api/v1/development/edit/edit-test/apply", json={})
    assert rejected.status_code == 200 and replay.status_code == 409
    assert (root / "main.py").read_text() == "old = 1\n"


def test_restored_status_and_undo_are_available_without_provider_calls(tmp_path):
    proposal_db, conversation_db = tmp_path.parent / f"{tmp_path.name}-proposals.sqlite3", tmp_path.parent / f"{tmp_path.name}-conversations.sqlite3"
    checkpoint_db = tmp_path.parent / f"{tmp_path.name}-checkpoints.json"
    client, gateway, root, _, response = proposal(root=tmp_path, conversation_id="conversation", proposal_db=proposal_db, conversation_db=conversation_db)
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 200
    client.close()
    restarted = TestClient(create_app(settings=Settings(), gateway=ProposalGateway([]), edit_proposal_db_path=proposal_db, conversation_db_path=conversation_db, checkpoint_storage_path=checkpoint_db))
    workspace_id = restarted.post("/api/v1/development/workspaces/open", json={"workspace_path": str(root), "trusted": True}).json()["workspace_id"]
    proposal_state = restarted.get("/api/v1/development/edit", params={"workspace_id": workspace_id, "conversation_id": response.json()["conversation_id"]}).json()[0]
    assert proposal_state["status"] == "applied"
    undone = restarted.post("/api/v1/development/edit/edit-test/undo", json={"workspace_id": workspace_id, "conversation_id": response.json()["conversation_id"]})
    assert undone.status_code == 200 and (root / "main.py").read_text() == "old = 1\n"


def test_create_undo_preserves_later_user_content(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path, operation="create", path="new.py", proposed="approved\n")
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 200
    (root / "new.py").write_text("user replacement\n")
    undone = client.post("/api/v1/development/edit/edit-test/undo", json={})
    assert undone.status_code == 409 and (root / "new.py").read_text() == "user replacement\n"


def test_accept_remaining_changes_after_individual_review(tmp_path):
    gateway = ProposalGateway([
        {"path": "a.py", "change_type": "create", "proposed_content": "a = 1\n", "explanation": "a"},
        {"path": "b.py", "change_type": "create", "proposed_content": "b = 2\n", "explanation": "b"},
    ])
    client = TestClient(create_app(settings=Settings(), gateway=gateway, checkpoint_storage_path=tmp_path / "checkpoints.json"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    response = client.post("/api/v1/development/edit/propose", json={"task_id": "remaining", "workspace_id": workspace_id, "task": "Add two modules"})
    assert response.status_code == 200
    assert client.post("/api/v1/development/edit/remaining/apply", json={"paths": ["a.py"]}).json()["status"] == "pending"
    result = client.post("/api/v1/development/edit/remaining/apply", json={})
    assert result.status_code == 200 and result.json()["status"] == "applied"
    assert (tmp_path / "a.py").read_text() == "a = 1\n" and (tmp_path / "b.py").read_text() == "b = 2\n"
    assert client.post("/api/v1/development/edit/remaining/undo", json={}).status_code == 200
    assert not (tmp_path / "a.py").exists() and not (tmp_path / "b.py").exists()


def test_partial_undo_keeps_remaining_pending_changes_approvable_and_undoable(tmp_path):
    gateway = ProposalGateway([
        {"path": "a.py", "change_type": "create", "proposed_content": "a = 1\n", "explanation": "a"},
        {"path": "b.py", "change_type": "create", "proposed_content": "b = 2\n", "explanation": "b"},
    ])
    client = TestClient(create_app(settings=Settings(), gateway=gateway, checkpoint_storage_path=tmp_path / "checkpoints.json"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    proposal_response = client.post("/api/v1/development/edit/propose", json={"task_id": "partial-undo", "workspace_id": workspace_id, "task": "Add two modules"})
    proposal_data = proposal_response.json()
    assert proposal_response.status_code == 200
    assert client.post("/api/v1/development/edit/partial-undo/apply", json={"paths": ["a.py"]}).status_code == 200
    undo = client.post("/api/v1/development/edit/partial-undo/undo", json={})
    assert undo.status_code == 200 and not (tmp_path / "a.py").exists()
    state = client.get("/api/v1/development/edit/partial-undo", params={"workspace_id": workspace_id})
    assert state.status_code == 200 and state.json()["status"] == "pending"
    second_apply = client.post("/api/v1/development/edit/partial-undo/apply", json={})
    assert second_apply.status_code == 200 and second_apply.json()["status"] == "partial"
    second_undo = client.post("/api/v1/development/edit/partial-undo/undo", json={})
    assert second_undo.status_code == 200 and not (tmp_path / "a.py").exists() and not (tmp_path / "b.py").exists()
    assert proposal_data["change_set_id"] == second_apply.json()["change_set_id"]


def test_reject_remaining_changes_keeps_applied_file_and_reports_partial(tmp_path):
    gateway = ProposalGateway([
        {"path": "a.py", "change_type": "create", "proposed_content": "a = 1\n", "explanation": "a"},
        {"path": "b.py", "change_type": "create", "proposed_content": "b = 2\n", "explanation": "b"},
    ])
    client = TestClient(create_app(settings=Settings(), gateway=gateway, checkpoint_storage_path=tmp_path / "checkpoints.json"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    response = client.post("/api/v1/development/edit/propose", json={"task_id": "reject-remaining", "workspace_id": workspace_id, "task": "Add two modules"})
    assert response.status_code == 200
    assert client.post("/api/v1/development/edit/reject-remaining/apply", json={"paths": ["a.py"]}).status_code == 200
    rejected = client.post("/api/v1/development/edit/reject-remaining/reject", json={})
    assert rejected.status_code == 200 and rejected.json()["status"] == "partial"
    assert (tmp_path / "a.py").exists() and not (tmp_path / "b.py").exists()


def test_explicit_reject_all_marks_every_file_rejected(tmp_path):
    gateway = ProposalGateway([
        {"path": "a.py", "change_type": "create", "proposed_content": "a = 1\n", "explanation": "a"},
        {"path": "b.py", "change_type": "create", "proposed_content": "b = 2\n", "explanation": "b"},
    ])
    client = TestClient(create_app(settings=Settings(), gateway=gateway))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    response = client.post("/api/v1/development/edit/propose", json={"task_id": "reject-all", "workspace_id": workspace_id, "task": "Add two modules"})
    rejected = client.post("/api/v1/development/edit/reject-all/reject", json={})
    assert response.status_code == 200 and rejected.json()["status"] == "rejected"
    assert all(item["status"] == "rejected" for item in rejected.json()["changes"])
    assert not (tmp_path / "a.py").exists() and not (tmp_path / "b.py").exists()


def test_duplicate_proposal_id_cannot_be_bound_to_another_workspace(tmp_path):
    database = tmp_path.parent / f"{tmp_path.name}-global-proposals.sqlite3"
    client, _, _, workspace_id, response = proposal(root=tmp_path, proposal_db=database)
    sibling = tmp_path.parent / f"{tmp_path.name}-sibling"
    sibling.mkdir()
    other = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(sibling), "trusted": True}).json()["workspace_id"]
    second = client.post("/api/v1/development/edit/propose", json={"task_id": "edit-test", "workspace_id": other, "task": "Modify another file"})
    assert response.status_code == 200 and second.status_code == 409


def test_proposal_restored_after_file_changed_becomes_conflict(tmp_path):
    proposal_db, conversation_db = tmp_path.parent / f"{tmp_path.name}-proposals.sqlite3", tmp_path.parent / f"{tmp_path.name}-conversations.sqlite3"
    client, _, root, _, response = proposal(root=tmp_path, conversation_id="conversation", proposal_db=proposal_db, conversation_db=conversation_db)
    client.close()
    (root / "main.py").write_text("newer external version\n")
    restarted = TestClient(create_app(settings=Settings(), gateway=ProposalGateway([]), edit_proposal_db_path=proposal_db, conversation_db_path=conversation_db))
    workspace_id = restarted.post("/api/v1/development/workspaces/open", json={"workspace_path": str(root), "trusted": True}).json()["workspace_id"]
    state = restarted.get("/api/v1/development/edit", params={"workspace_id": workspace_id, "conversation_id": response.json()["conversation_id"]}).json()[0]
    result = restarted.post("/api/v1/development/edit/edit-test/apply", json={"workspace_id": workspace_id, "conversation_id": response.json()["conversation_id"]})
    assert state["status"] == "pending" and result.status_code == 409
    assert (root / "main.py").read_text() == "newer external version\n"


def test_crash_during_second_create_is_reconciled_without_reapplying(tmp_path, monkeypatch):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    storage = tmp_path / "checkpoints.json"
    service = CheckpointService(workspace, storage)
    original_create = workspace.create_file
    def crash_second(workspace_id_arg, path, content):
        if path == "b.py":
            raise KeyboardInterrupt("simulated process stop")
        return original_create(workspace_id_arg, path, content)
    monkeypatch.setattr(workspace, "create_file", crash_second)
    changes = [
        ProposedChange(path="a.py", change_type="create", proposed_content="a = 1\n"),
        ProposedChange(path="b.py", change_type="create", proposed_content="b = 2\n"),
    ]
    with __import__("pytest").raises(KeyboardInterrupt):
        service.apply(workspace_id, changes, task_id="crash-apply")
    restarted_workspace = WorkspaceService()
    restarted_id, _ = restarted_workspace.open_workspace(str(tmp_path), trusted=True)
    restored = CheckpointService(restarted_workspace, storage)
    results = restored.reconcile_workspace(restarted_id)
    assert results[0]["operation_state"] == "interrupted_rolled_back"
    assert not (tmp_path / "a.py").exists() and not (tmp_path / "b.py").exists()


def test_crash_during_undo_is_reconciled_to_original_state(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("before\n")
    storage = tmp_path / "checkpoints.json"
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path), trusted=True)
    service = CheckpointService(workspace, storage)
    checkpoint = service.apply(workspace_id, [ProposedChange(path="a.py", change_type="modify", original_hash=content_hash("before\n"), proposed_content="after\n")])
    def crash_restore(*args, **kwargs):
        raise KeyboardInterrupt("simulated stop during undo")
    monkeypatch.setattr(workspace, "save_file", crash_restore)
    with __import__("pytest").raises(KeyboardInterrupt):
        service.undo(checkpoint.checkpoint_id)
    restarted_workspace = WorkspaceService()
    restarted_id, _ = restarted_workspace.open_workspace(str(tmp_path), trusted=True)
    restored = CheckpointService(restarted_workspace, storage)
    result = restored.reconcile_workspace(restarted_id)
    assert result[0]["operation_state"] == "restored" and (tmp_path / "a.py").read_text() == "before\n"


def test_normalized_traversal_proposal_path_is_not_applied(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path, path="folder/../main.py", operation="create", proposed="bad")
    assert response.status_code == 200 and response.json()["changes"][0]["validation_status"] == "invalid"
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 409
    assert not (root / "main.py").exists()


def test_multiple_new_files_can_be_approved_as_one_atomic_proposal(tmp_path):
    gateway = ProposalGateway([
        {"path": "index.html", "change_type": "create", "proposed_content": "<main></main>\n", "explanation": "markup"},
        {"path": "styles.css", "change_type": "create", "proposed_content": "main { display: block }\n", "explanation": "style"},
        {"path": "script.js", "change_type": "create", "proposed_content": "document.title = 'Demo'\n", "explanation": "script"},
    ])
    client = TestClient(create_app(settings=Settings(), gateway=gateway, checkpoint_storage_path=tmp_path / "checkpoints.json"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    response = client.post("/api/v1/development/edit/propose", json={"task_id": "web-triplet", "workspace_id": workspace_id, "task": "Create a small web page"})
    applied = client.post("/api/v1/development/edit/web-triplet/apply", json={})
    assert response.status_code == 200 and applied.status_code == 200 and applied.json()["status"] == "applied"
    assert [(tmp_path / name).exists() for name in ("index.html", "styles.css", "script.js")] == [True, True, True]


def test_html_css_javascript_partial_approval_respects_declared_dependencies(tmp_path):
    gateway = ProposalGateway([
        {"path": "index.html", "change_type": "create", "proposed_content": "<main><form></form></main>\n", "explanation": "Markup"},
        {"path": "styles.css", "change_type": "create", "proposed_content": "main { display: grid }\n", "explanation": "Styles", "depends_on": ["index.html"]},
        {"path": "script.js", "change_type": "create", "proposed_content": "document.title = 'Login'\n", "explanation": "Behavior", "depends_on": ["index.html", "styles.css"]},
    ])
    client = TestClient(create_app(settings=Settings(), gateway=gateway, checkpoint_storage_path=tmp_path / "checkpoints.json"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    response = client.post("/api/v1/development/edit/propose", json={"task_id": "dependent-web", "workspace_id": workspace_id, "task": "Create a login page with separate CSS and JavaScript"})
    assert response.status_code == 200
    assert response.json()["changes"][2]["depends_on"] == ["index.html", "styles.css"]
    early_script = client.post("/api/v1/development/edit/dependent-web/apply", json={"paths": ["script.js"]})
    early_styles = client.post("/api/v1/development/edit/dependent-web/apply", json={"paths": ["styles.css"]})
    early_reject = client.post("/api/v1/development/edit/dependent-web/reject", json={"paths": ["index.html"]})
    assert early_script.status_code == 409 and early_script.json()["detail"]["code"] == "edit_dependency_pending"
    assert "Accept index.html and styles.css before accepting script.js." in early_script.json()["detail"]["message"]
    assert early_styles.status_code == 409 and "Accept index.html before accepting styles.css." in early_styles.json()["detail"]["message"]
    assert early_reject.status_code == 409 and early_reject.json()["detail"]["code"] == "edit_dependency_pending"
    assert "script.js" in early_reject.json()["detail"]["message"]
    assert all(not (tmp_path / name).exists() for name in ("index.html", "styles.css", "script.js"))
    base = client.post("/api/v1/development/edit/dependent-web/apply", json={"paths": ["index.html"]})
    assert base.status_code == 200 and (tmp_path / "index.html").exists()
    assert not (tmp_path / "styles.css").exists() and not (tmp_path / "script.js").exists()
    styles = client.post("/api/v1/development/edit/dependent-web/apply", json={"paths": ["styles.css"]})
    assert styles.status_code == 200 and (tmp_path / "styles.css").exists()
    assert not (tmp_path / "script.js").exists()
    dependent = client.post("/api/v1/development/edit/dependent-web/apply", json={"paths": ["script.js"]})
    assert dependent.status_code == 200 and dependent.json()["status"] == "applied"
    undone = client.post("/api/v1/development/edit/dependent-web/undo", json={})
    assert undone.status_code == 200 and all(not (tmp_path / name).exists() for name in ("index.html", "styles.css", "script.js"))


def test_missing_declared_dependency_invalidates_proposal(tmp_path):
    gateway = ProposalGateway([{"path": "script.js", "change_type": "create", "proposed_content": "ok\n", "explanation": "script", "depends_on": ["index.html"]}])
    client = TestClient(create_app(settings=Settings(), gateway=gateway))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    response = client.post("/api/v1/development/edit/propose", json={"task_id": "missing-dependency", "workspace_id": workspace_id, "task": "Create script.js"})
    assert response.status_code == 200 and response.json()["changes"][0]["validation_status"] == "invalid"
    assert client.post("/api/v1/development/edit/missing-dependency/apply", json={}).status_code == 409
    assert not (tmp_path / "script.js").exists()


def test_workspace_switch_does_not_restore_another_roots_proposals(tmp_path):
    database = tmp_path.parent / f"{tmp_path.name}-workspace-scope.sqlite3"
    client, _, _, _, response = proposal(root=tmp_path, conversation_id="conversation", proposal_db=database)
    sibling = tmp_path.parent / f"{tmp_path.name}-workspace-other"
    sibling.mkdir()
    other_workspace = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(sibling), "trusted": True}).json()["workspace_id"]
    listed = client.get("/api/v1/development/edit", params={"workspace_id": other_workspace, "conversation_id": response.json()["conversation_id"]})
    assert listed.status_code == 404 and listed.json() == {"detail": {"code": "unknown_conversation", "message": "Conversation does not belong to this workspace."}}


def test_rejected_status_persists_across_backend_restart(tmp_path):
    proposal_db, conversation_db = tmp_path.parent / f"{tmp_path.name}-proposals.sqlite3", tmp_path.parent / f"{tmp_path.name}-conversations.sqlite3"
    client, _, root, _, response = proposal(root=tmp_path, conversation_id="conversation", proposal_db=proposal_db, conversation_db=conversation_db)
    rejected = client.post("/api/v1/development/edit/edit-test/reject", json={"proposal_id": response.json()["change_set_id"]})
    assert rejected.status_code == 200
    client.close()
    restarted = TestClient(create_app(settings=Settings(), gateway=ProposalGateway([]), edit_proposal_db_path=proposal_db, conversation_db_path=conversation_db))
    workspace_id = restarted.post("/api/v1/development/workspaces/open", json={"workspace_path": str(root), "trusted": True}).json()["workspace_id"]
    restored = restarted.get("/api/v1/development/edit", params={"workspace_id": workspace_id, "conversation_id": response.json()["conversation_id"]})
    replay = restarted.post("/api/v1/development/edit/edit-test/apply", json={"workspace_id": workspace_id, "conversation_id": response.json()["conversation_id"]})
    assert restored.status_code == 200 and restored.json()[0]["status"] == "rejected"
    assert replay.status_code == 409 and (root / "main.py").read_text() == "old = 1\n"


def test_review_preview_reuses_original_checkpoint_after_apply(tmp_path):
    client, _, root, _, response = proposal(root=tmp_path, conversation_id="conversation")
    assert response.status_code == 200
    assert client.post("/api/v1/development/edit/edit-test/apply", json={}).status_code == 200
    query = {"workspace_id": response.json()["workspace_id"], "conversation_id": response.json()["conversation_id"], "proposal_id": response.json()["change_set_id"]}
    preview = client.get("/api/v1/development/edit/edit-test/preview/main.py", params=query)
    assert preview.status_code == 200
    assert preview.json()["original_content"] == "old = 1\n" and preview.json()["proposed_content"] == "new = 2\n"
    assert (root / "main.py").read_text() == "new = 2\n"


@__import__("pytest").mark.parametrize(
    ("task", "expected_paths", "create"),
    [
        ("Add a Python function for addition", ["example.py"], True),
        ("Modify the existing Python function", ["example.py"], False),
        ("Fix the existing JavaScript function", ["src/utils.js"], False),
        ("Modify the TypeScript module", ["src/example.ts"], False),
        ("Create an HTML CSS JS multi-file login page", ["index.html", "styles.css", "script.js"], True),
        ("Create styles.css with a responsive CSS layout", ["styles.css"], True),
        ("Update the README documentation", ["README.md"], False),
        ("Create a unit test", ["tests/test_example.py"], True),
        ("Create an HTML login page", ["login.html"], True),
    ],
)
def test_each_mock_fixture_uses_proposal_approval_checkpoint_and_undo(tmp_path, task, expected_paths, create):
    gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0))
    client = TestClient(create_app(settings=Settings(model_max_retries=0), gateway=gateway, checkpoint_storage_path=tmp_path / "checkpoints.json"))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    originals = {}
    if not create:
        for path in expected_paths:
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("original fixture content\n", encoding="utf-8")
            originals[path] = "original fixture content\n"
    proposal_response = client.post("/api/v1/development/edit/propose", json={"task_id": "fixture-production", "workspace_id": workspace_id, "task": task})
    assert proposal_response.status_code == 200, proposal_response.text
    proposal_data = proposal_response.json()
    assert [change["path"] for change in proposal_data["changes"]] == expected_paths
    assert all(not (tmp_path / path).exists() for path in expected_paths) if create else all((tmp_path / path).read_text(encoding="utf-8") == originals[path] for path in expected_paths)
    applied = client.post("/api/v1/development/edit/fixture-production/apply", json={"proposal_id": proposal_data["change_set_id"]})
    assert applied.status_code == 200 and all((tmp_path / item["path"]).read_text(encoding="utf-8") == item["proposed_content"] for item in proposal_data["changes"])
    undone = client.post("/api/v1/development/edit/fixture-production/undo", json={"proposal_id": proposal_data["change_set_id"]})
    assert undone.status_code == 200
    assert all((not (tmp_path / path).exists()) if create else (tmp_path / path).read_text(encoding="utf-8") == originals[path] for path in expected_paths)
