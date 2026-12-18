import json

from backend.services.agent_command_service import AgentCommandService
from backend.services.verification_service import VerificationService
from backend.services.workspace_service import WorkspaceService


def test_verification_uses_configured_scripts_and_package_manager(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({
        "name": "sample-ui",
        "scripts": {
            "typecheck": "tsc --noEmit",
            "test": "vitest run",
            "lint": "eslint .",
            "build": "vite build",
        },
    }), encoding="utf-8")
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "View.tsx").write_text("export const View = () => null;\n", encoding="utf-8")
    (tmp_path / "src" / "View.test.tsx").write_text("", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    verifier = VerificationService(workspace, AgentCommandService(workspace))

    checks = verifier.plan(workspace_id, ["src/View.tsx"])

    assert [check["name"] for check in checks] == [
        "sample-ui typecheck", "sample-ui test", "sample-ui lint", "sample-ui build",
    ]
    assert all(check["command"].command[:2] == ["pnpm", "run"] for check in checks)
    assert all(check["command"].cwd == str(tmp_path.resolve()) for check in checks)


def test_verification_does_not_invent_checks_or_run_for_unrelated_files(tmp_path):
    (tmp_path / "README.md").write_text("project notes", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    verifier = VerificationService(workspace, AgentCommandService(workspace))

    assert verifier.plan(workspace_id, ["README.md"]) == []


def test_python_verification_queues_ruff_without_running_it(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "test_main.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    monkeypatch.setattr("backend.services.verification_service.shutil.which", lambda name: "ruff" if name == "ruff" else None)
    verifier = VerificationService(workspace, AgentCommandService(workspace))
    checks = verifier.plan(workspace_id, ["main.py"])
    ruff = next(check for check in checks if check["name"] == "Ruff")
    assert ruff["command"].command == ["ruff", "check", "main.py"]
