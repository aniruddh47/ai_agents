import os

import pytest

from backend.agents.development.schemas import SearchRequest
from backend.services.workspace_service import WorkspaceError, WorkspaceService


def test_workspace_service_scopes_files_and_excludes_secrets(tmp_path):
    (tmp_path / "main.py").write_text("print('hello')", encoding="utf-8")
    (tmp_path / ".env").write_text("GROQ_API_KEY=synthetic", encoding="utf-8")
    (tmp_path / ".env.local").write_text("SECRET=synthetic", encoding="utf-8")
    (tmp_path / "private.pem").write_text("PRIVATE KEY", encoding="utf-8")
    service = WorkspaceService()
    workspace_id, _ = service.open_workspace(str(tmp_path))
    files = service.list_files(workspace_id)
    assert any(item.path == "main.py" for item in files)
    assert all(item.path != ".env" for item in files)
    assert all(item.path not in {".env.local", "private.pem"} for item in files)
    assert service.read_file(workspace_id, "main.py")[0] == "print('hello')"
    with pytest.raises(WorkspaceError, match="not readable"):
        service.read_file(workspace_id, "private.pem")
    with pytest.raises(WorkspaceError, match="Sensitive"):
        service.save_file(workspace_id, ".env.local", "SECRET=changed")
    with pytest.raises(WorkspaceError, match="escapes"):
        service.read_file(workspace_id, "../outside.txt")


def test_workspace_service_search(tmp_path):
    (tmp_path / "main.py").write_text("needle = True\n", encoding="utf-8")
    service = WorkspaceService()
    workspace_id, _ = service.open_workspace(str(tmp_path))
    results = service.search(workspace_id, SearchRequest(query="needle"))
    assert [(result.path, result.line) for result in results] == [("main.py", 1)]


def test_workspace_service_file_operations(tmp_path):
    service = WorkspaceService()
    workspace_id, _ = service.open_workspace(str(tmp_path))
    service.create_folder(workspace_id, "src")
    service.create_file(workspace_id, "src/new.py", "print('new')")
    assert service.read_file(workspace_id, "src/new.py")[0] == "print('new')"
    assert service.rename(workspace_id, "src/new.py", "renamed.py") == "src/renamed.py"
    service.copy(workspace_id, "src/renamed.py", "src/copied.py")
    service.move(workspace_id, "src/copied.py", "copied.py")
    service.delete(workspace_id, "copied.py")
    with pytest.raises(WorkspaceError, match="does not exist"):
        service.read_file(workspace_id, "copied.py")


def test_workspace_identity_reuses_canonical_path_variants(tmp_path):
    identity_path = tmp_path / "workspace-identities.json"
    service = WorkspaceService(identity_path=identity_path)
    first, _ = service.open_workspace(str(tmp_path), trusted=True)

    variants = [str(tmp_path) + os.sep]
    if os.name == "nt":
        variants.append(str(tmp_path).swapcase())
    for variant in variants:
        reopened, _ = service.open_workspace(variant)
        assert reopened == first
        assert service.is_trusted(reopened)

    restarted = WorkspaceService(identity_path=identity_path)
    restored, _ = restarted.open_workspace(str(tmp_path))
    assert restored == first


def test_workspace_identity_restore_rejects_ambiguous_old_records(tmp_path):
    identity_path = tmp_path / "workspace-identities.json"
    service = WorkspaceService(identity_path=identity_path)
    adopted = service.restore_persisted_identities([
        (str(tmp_path), "workspace-a"),
        (str(tmp_path), "workspace-b"),
    ])
    assert adopted == {}
    workspace_id, _ = service.open_workspace(str(tmp_path))
    assert workspace_id not in {"workspace-a", "workspace-b"}
