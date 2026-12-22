from backend.services.autonomous_testing_service import AutonomousTestingService
import asyncio
from types import SimpleNamespace


def test_parse_json_supports_fenced_response():
    payload = AutonomousTestingService._parse_json(
        '```json\n{"test_files":[{"path":"tests/test_x.py","content":"x"}],"test_cases":[]}\n```'
    )
    assert payload["test_files"][0]["path"] == "tests/test_x.py"


def test_parse_json_recovers_json_embedded_in_text():
    payload = AutonomousTestingService._parse_json(
        'Generated plan:\n{"test_files":[],"test_cases":[]}\n'
    )
    assert payload == {"test_files": [], "test_cases": []}


def test_run_waits_for_test_file_approval():
    class Workspace:
        pass

    class TestExplorer:
        pass

    class EditService:
        proposals = {"test-task": SimpleNamespace(status="pending", changes=[])}

    class Gateway:
        pass

    service = AutonomousTestingService(Workspace(), TestExplorer(), EditService(), Gateway())
    service._workflows["wf"] = {
        "workflow_id": "wf",
        "workspace_id": "workspace",
        "proposal_task_id": "test-task",
        "test_files": [{"path": "tests/test_x.py"}],
        "changed_paths": [],
        "attempt": 0,
        "max_attempts": 3,
    }
    report = asyncio.run(service.run("wf"))
    assert report["status"] == "awaiting_test_approval"


def test_run_reaches_retry_limit():
    class Workspace:
        def read_file(self, *_args, **_kwargs):
            raise FileNotFoundError

    class TestExplorer:
        async def run(self, *_args, **_kwargs):
            return {"status": "failed", "path": "tests/test_x.py", "output": "failure"}

    class EditService:
        proposals = {
            "test-task": SimpleNamespace(
                status="applied",
                changes=[SimpleNamespace(status="applied")],
            )
        }

    class Gateway:
        async def complete(self, *_args, **_kwargs):
            raise RuntimeError("analysis unavailable")

    service = AutonomousTestingService(Workspace(), TestExplorer(), EditService(), Gateway())
    service._workflows["wf"] = {
        "workflow_id": "wf",
        "workspace_id": "workspace",
        "proposal_task_id": "test-task",
        "test_files": [{"path": "tests/test_x.py"}],
        "changed_paths": [],
        "attempt": 2,
        "max_attempts": 3,
    }
    report = asyncio.run(service.run("wf"))
    assert report["status"] == "retry_limit_reached"
    assert report["failure_analysis"]["category"] == "analysis_error"
