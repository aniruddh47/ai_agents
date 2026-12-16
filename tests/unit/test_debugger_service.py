import pytest

from backend.services.debugger_service import DebuggerService
from backend.services.workspace_service import WorkspaceService


def test_debugger_rejects_non_python_or_outside_workspace_targets(tmp_path):
    (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("not executable\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, root = workspace.open_workspace(str(tmp_path))
    service = DebuggerService(workspace)

    service._validate_request(root, workspace_id, {
        "type": "request",
        "command": "launch",
        "arguments": {"program": "main.py"},
    })

    with pytest.raises(ValueError, match="Python files"):
        service._validate_request(root, workspace_id, {
            "type": "request",
            "command": "launch",
            "arguments": {"program": "notes.txt"},
        })

    with pytest.raises(ValueError, match="outside this workspace"):
        service._validate_request(root, workspace_id, {
            "type": "request",
            "command": "launch",
            "arguments": {"program": str(tmp_path.parent / "outside.py")},
        })


def test_debugger_rejects_unsupported_commands(tmp_path):
    workspace = WorkspaceService()
    workspace_id, root = workspace.open_workspace(str(tmp_path))
    service = DebuggerService(workspace)

    with pytest.raises(ValueError, match="not allowed"):
        service._validate_request(root, workspace_id, {
            "type": "request",
            "command": "runInTerminal",
        })
