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


def test_project_summary_detects_framework_dependencies_and_manifest_updates(tmp_path):
    (tmp_path / "package.json").write_text(
        '{"name":"mantis-ui","dependencies":{"react":"^19.0.0","vite":"^6.0.0"},"scripts":{"build":"tsc -b && vite build"}}',
        encoding="utf-8",
    )
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "App.tsx").write_text("export default function App() { return null; }\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    context_service = ContextService(workspace)

    first = context_service.project_summary(workspace_id)
    assert "React" in first or "react@^19.0.0" in first
    assert "pnpm" in first
    assert "Available scripts: build" in first
    assert "TSX" in first

    (tmp_path / "package.json").write_text(
        '{"name":"mantis-ui","dependencies":{"react":"^20.0.0"}}', encoding="utf-8"
    )
    second = context_service.project_summary(workspace_id)
    assert "react@^20.0.0" in second
    assert "vite@^6.0.0" not in second


def test_workspace_context_uses_task_query_for_indexed_code(tmp_path):
    source = tmp_path / "login.py"
    source.write_text("def authenticate_user(token):\n    return token\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    from backend.services.code_index_service import CodeIndexService

    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    index.refresh(workspace_id)
    context, files = ContextService(workspace, code_index=index).build_context(
        workspace_id, context_refs=["@workspace"], query="Implement user authentication using token validation",
    )
    assert "authenticate_user" in context
    assert "login.py" in files
