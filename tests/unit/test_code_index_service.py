from backend.services.code_index_service import CodeIndexService
from backend.services.workspace_service import WorkspaceService


def test_code_index_persists_symbols_search_and_context(tmp_path):
    (tmp_path / "main.py").write_text(
        "class Worker:\n"
        "    def run(self):\n"
        "        return 42\n",
        encoding="utf-8",
    )
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    database = tmp_path / "state" / "code-index.sqlite3"
    index = CodeIndexService(workspace, database)

    status = index.refresh(workspace_id)

    assert status["status"] == "ready"
    assert status["file_count"] == 1
    assert status["symbol_count"] == 2
    assert index.symbols(workspace_id, "Worker")[0]["kind"] == "class"
    assert index.search(workspace_id, "return 42")[0].path == "main.py"
    assert index.context_chunks(workspace_id, "run 42")[0]["line_start"] == 1

    reopened = CodeIndexService(workspace, database)
    assert reopened.status(workspace_id)["file_count"] == 1
    assert reopened.symbols(workspace_id, "run")[0]["name"] == "run"


def test_code_index_updates_and_removes_deleted_files(tmp_path):
    source = tmp_path / "main.py"
    source.write_text("def first():\n    return 1\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "code-index.sqlite3")
    index.refresh(workspace_id)

    source.write_text("def second():\n    return 2\n", encoding="utf-8")
    index.refresh(workspace_id)
    assert index.symbols(workspace_id, "first") == []
    assert index.symbols(workspace_id, "second")[0]["name"] == "second"
    assert index.search(workspace_id, "return 2")[0].path == "main.py"

    source.unlink()
    index.refresh(workspace_id)
    assert index.status(workspace_id)["file_count"] == 0
    assert index.symbols(workspace_id) == []
    assert index.search(workspace_id, "return 2") == []


def test_code_index_respects_ignore_and_sensitive_file_rules(tmp_path):
    (tmp_path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
    (tmp_path / "ignored.py").write_text("def ignored():\n    pass\n", encoding="utf-8")
    (tmp_path / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    (tmp_path / "safe.py").write_text("def safe():\n    pass\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "code-index.sqlite3")

    status = index.refresh(workspace_id)

    assert status["file_count"] == 2
    assert {item["name"] for item in index.symbols(workspace_id)} == {"safe"}


def test_code_index_does_not_return_all_context_when_query_has_no_hits(tmp_path):
    (tmp_path / "main.py").write_text("def safe():\n    return 1\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "code-index.sqlite3")
    index.refresh(workspace_id)

    assert index.context_chunks(workspace_id, "missing-token") == []


def test_code_index_persists_local_embeddings_and_returns_ranking_metadata(tmp_path):
    (tmp_path / "auth.py").write_text(
        "def authorize_request(credentials):\n"
        "    return credentials.is_valid\n",
        encoding="utf-8",
    )
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "code-index.sqlite3")
    index.refresh(workspace_id)

    chunks = index.context_chunks(workspace_id, "authorize request", signals={"active_file": "auth.py"})

    assert chunks and chunks[0]["path"] == "auth.py"
    assert "score" in chunks[0] and "active file" in chunks[0]["reasons"]
    with index._connect() as connection:
        assert connection.execute("SELECT embedding_json FROM chunks").fetchone()["embedding_json"] != "[]"
