from backend.agents.development.config import MAX_CONTEXT_CHARS
from backend.services.context_service import ContextService
from backend.services.code_index_service import CodeIndexService
from backend.services.workspace_service import WorkspaceService


def test_context_includes_rules_and_respects_mantisignore(tmp_path):
    (tmp_path / ".mantis").mkdir()
    (tmp_path / ".mantis" / "rules.md").write_text("Use small pure functions.\n", encoding="utf-8")
    (tmp_path / ".mantisignore").write_text("private.py\n", encoding="utf-8")
    (tmp_path / "main.py").write_text("print('main')\n", encoding="utf-8")
    (tmp_path / "private.py").write_text("print('private')\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    context, files = ContextService(workspace).build_context(workspace_id, context_refs=["@workspace", "@file:main.py", "@file:private.py"])

    assert "Use small pure functions." in context
    assert "private.py" not in context
    assert "private.py" not in files
    assert "main.py" in files


def test_context_deduplicates_current_file_and_file_reference(tmp_path):
    content = "def answer():\n    return 42\n"
    (tmp_path / "main.py").write_text(content, encoding="utf-8")
    (tmp_path / "copy.py").write_text(content, encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    context, files = ContextService(workspace).build_context(
        workspace_id,
        current_file="main.py",
        current_content=content,
        context_refs=["@file:main.py", "@file:copy.py"],
    )

    assert context.count("def answer()") == 1
    assert files == ["main.py"]


def test_context_uses_persistent_index_for_workspace_query(tmp_path):
    (tmp_path / "auth.py").write_text(
        "def validate_token(token):\n"
        "    return token == 'expected'\n",
        encoding="utf-8",
    )
    (tmp_path / "notes.txt").write_text("Unrelated notes\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "code-index.sqlite3")
    index.refresh(workspace_id)

    context, _ = ContextService(workspace, index).build_context(
        workspace_id,
        context_refs=["@workspace"],
        query="validate_token",
    )

    assert "RELEVANT INDEXED CODE:" in context
    assert "auth.py:1-2" in context
    assert "def validate_token" in context


def test_context_manifest_excludes_a_retrieved_snippet_on_later_requests(tmp_path):
    (tmp_path / "auth.py").write_text("def validate_token(token):\n    return token == 'expected'\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "code-index.sqlite3")
    index.refresh(workspace_id)
    service = ContextService(workspace, index)

    initial, _ = service.build_context(workspace_id, context_refs=["@workspace"], query="validate_token")
    item = next(item for item in service.diagnostics(workspace_id)["items"] if item["source"] == "indexed_code")
    excluded, _ = service.build_context(
        workspace_id, context_refs=["@workspace"], query="validate_token", excluded_context_ids=[item["id"]]
    )

    assert "def validate_token" in initial
    assert "def validate_token" not in excluded


def test_context_has_a_bounded_prompt_budget(tmp_path):
    (tmp_path / "large.txt").write_text("x" * 50_000, encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    context, _ = ContextService(workspace).build_context(
        workspace_id,
        context_refs=["@file:large.txt"],
    )

    assert len(context) <= MAX_CONTEXT_CHARS
