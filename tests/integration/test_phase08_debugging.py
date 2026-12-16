from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.agents.development.schemas import AgentCommand, AgentCommandResult
from backend.core.config import Settings
from backend.main import create_app
from backend.services.checkpoint_service import CheckpointService
from backend.services.debugging_service import DebuggingEngine
from backend.services.agent_command_service import AgentCommandService
from backend.services.workspace_service import WorkspaceService
from backend.agents.development.schemas import ProposedChange
from tests.conftest import authorized_client


TestClient = authorized_client


class FailingVerificationCommand:
    def __init__(self, workspace_id: str, root: str):
        self.workspace_id = workspace_id
        self.root = root

    def validate(self, workspace_id, command, timeout_seconds):
        return AgentCommand(command=list(command), cwd=self.root, timeout_seconds=timeout_seconds, approval_key="offline")

    async def run(self, workspace_id, command):
        return AgentCommandResult(
            command=command.command,
            exit_code=1,
            stdout="",
            stderr='File "calculator.py", line 7\nAssertionError: expected 5 got 4',
            duration_ms=2,
        )


def test_verification_endpoint_persists_structured_debugging_evidence(mock_gateway, tmp_path):
    (tmp_path / "calculator.py").write_text("return 4\n", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    service = client.app.state.agent_service
    task_id = "phase08-api-debug"
    service.loop.command_service = FailingVerificationCommand(workspace_id, str(tmp_path.resolve()))
    debugging = service.debugging.begin(file_hashes={"calculator.py": "before"}, checkpoint_id="cp-debug")
    service.tasks[task_id] = {
        "task_id": task_id,
        "workspace_id": workspace_id,
        "workspace_path": str(tmp_path),
        "status": "applied",
        "task": "Fix calculator",
        "progress": [],
        "debugging": debugging,
    }
    response = client.post(f"/api/v1/development/agent/{task_id}/verify", json={"command": ["pytest"], "timeout_seconds": 10})
    assert response.status_code == 200
    body = response.json()
    assert body["verification_status"] == "failed"
    assert body["debug_stage"] == "diagnosed"
    assert body["diagnostics"][0]["path"] == "calculator.py"
    assert body["diagnostics"][0]["line"] == 7
    assert body["checkpoint_available"] is True
    assert body["correction_budget"]["max_total_attempts"] == 8


def test_first_incorrect_mock_correction_then_second_correction_passes():
    engine = DebuggingEngine()
    state = engine.begin()
    engine.record_verification(state, command=["pytest"], exit_code=1, stderr="AssertionError: expected 5 got 4")
    diagnostic = state["diagnostics"][0]
    engine.record_correction(state, diagnostic_id=diagnostic["error_id"], root_cause="incorrect calculation", affected_files=["calculator.py"], intended_outcome="return 5", verification_method=["pytest"], patch_fingerprint="wrong-patch", approval_state="approved", application_state="applied")
    engine.complete_correction(state, patch_fingerprint="wrong-patch", applied=True, verification_passed=False, verification_output="AssertionError: expected 5 got 4")
    engine.record_correction(state, diagnostic_id=diagnostic["error_id"], root_cause="incorrect calculation", affected_files=["calculator.py"], intended_outcome="return 5", verification_method=["pytest"], patch_fingerprint="correct-patch", approval_state="approved", application_state="applied")
    engine.complete_correction(state, patch_fingerprint="correct-patch", applied=True, verification_passed=True)
    assert [item["verification_result"] for item in state["correction_history"]] == ["failed", "passed"]
    assert state["stage"] == "verified"
    assert state["total_correction_attempts"] == 2


def test_regression_summary_compares_before_and_after_verification():
    engine = DebuggingEngine()
    state = engine.begin()
    engine.record_baseline(state, command=["pytest"], exit_code=0, stdout="100 passed")
    engine.record_verification(state, command=["pytest"], exit_code=1, stdout="2 failed, 98 passed", stderr="FAILED tests/test_a.py\nFAILED tests/test_b.py")
    assert state["regression_summary"]["new_failed"] == 2
    assert len(state["new_regressions"]) == 2


def test_checkpoint_inspection_detects_external_modification_without_restoring(mock_gateway, tmp_path):
    (tmp_path / "main.py").write_text("value = 1\n", encoding="utf-8")
    client = TestClient(create_app(settings=Settings(), gateway=mock_gateway))
    workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(tmp_path)}).json()["workspace_id"]
    checkpoint_service: CheckpointService = client.app.state.checkpoint_service
    change = ProposedChange(path="main.py", change_type="modify", original_hash=None, proposed_content="value = 2\n")
    from backend.services.checkpoint_service import content_hash
    change.original_hash = content_hash("value = 1\n")
    checkpoint = checkpoint_service.apply(workspace_id, [change], task_id="phase08-checkpoint")
    (tmp_path / "main.py").write_text("developer change\n", encoding="utf-8")
    inspection = checkpoint_service.inspect(checkpoint.checkpoint_id)
    assert inspection["can_undo"] is False
    assert inspection["conflicts"] == ["main.py"]
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "developer change\n"


async def _run_local(command_service, workspace_id, command):
    approved = command_service.validate(workspace_id, command, 30)
    return await command_service.run(workspace_id, approved)


def test_real_local_verification_failure_then_success_is_recorded(tmp_path):
    (tmp_path / "bug.py").write_text("assert 2 + 2 == 5\n", encoding="utf-8")
    import asyncio
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    command_service = AgentCommandService(workspace)
    first = asyncio.run(_run_local(command_service, workspace_id, ["python", "bug.py"]))
    assert first.exit_code != 0
    engine = DebuggingEngine()
    state = engine.begin(file_hashes={"bug.py": "before"})
    engine.record_verification(state, command=first.command, exit_code=first.exit_code, stdout=first.stdout, stderr=first.stderr)
    assert state["stage"] == "diagnosed"
    (tmp_path / "bug.py").write_text("assert 2 + 2 == 4\n", encoding="utf-8")
    second = asyncio.run(_run_local(command_service, workspace_id, ["python", "bug.py"]))
    assert second.exit_code == 0
    engine.record_verification(state, command=second.command, exit_code=second.exit_code, stdout=second.stdout, stderr=second.stderr)
    assert state["stage"] == "verified"
    assert state["verification_result"]["exit_code"] == 0
