from backend.services.context_service import ContextService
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
