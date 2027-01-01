from backend.services.autonomous_testing_service import AutonomousTestingService
import asyncio
import json
from pathlib import Path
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


def test_test_workflow_does_not_start_during_active_agent_execution():
    service = AutonomousTestingService(
        SimpleNamespace(), SimpleNamespace(), SimpleNamespace(), SimpleNamespace(),
        execution_active=lambda _workspace_id: True,
    )
    report = asyncio.run(service.propose(workspace_id="workspace", changed_paths=["src/app.py"]))
    assert report["status"] == "agent_execution_active"
    assert "finish" in report["message"]


def test_blocked_test_workflow_is_durable_and_can_continue_after_execution():
    class Workspace:
        def root_for(self, _workspace_id):
            return Path.cwd()

        def read_file(self, _workspace_id, path):
            if path == "app.py":
                return "def answer(): return 42\n", "hash"
            raise FileNotFoundError(path)

    class TestExplorer:
        def discover(self, _workspace_id):
            return {"framework": "pytest", "runner_available": True}

    class EditService:
        def register(self, proposal):
            self.proposal = proposal

    class Gateway:
        async def complete(self, *_args, **_kwargs):
            return SimpleNamespace(
                content=json.dumps({"test_files": [{"path": "tests/test_app.py", "content": "def test_answer(): assert True\n"}], "test_cases": []}),
                model_used="mock", usage=SimpleNamespace(model_dump=lambda: {}), latency_ms=1,
            )

    active = {"value": True}
    service = AutonomousTestingService(Workspace(), TestExplorer(), EditService(), Gateway(), execution_active=lambda _id: active["value"])
    blocked = asyncio.run(service.propose(workspace_id="workspace", changed_paths=["app.py"], conversation_id="conversation"))
    assert blocked["workflow_id"]
    assert any(item["workflow_id"] == blocked["workflow_id"] for item in service.list_workflows("workspace", "conversation"))
    active["value"] = False
    resumed = asyncio.run(service.continue_proposal(blocked["workflow_id"]))
    assert resumed["workflow_id"] == blocked["workflow_id"]
    assert resumed["status"] == "awaiting_approval"
    assert resumed["proposal"]["changes"][0]["path"] == "tests/test_app.py"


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


def test_cancel_keeps_applied_test_files_and_marks_workflow_cancelled():
    class TestExplorer:
        async def cancel(self, workflow_id):
            self.cancelled = workflow_id
            return True

    service = AutonomousTestingService(SimpleNamespace(), TestExplorer(), SimpleNamespace(), SimpleNamespace())
    service._workflows["wf"] = {"workflow_id": "wf", "status": "running", "test_files": [{"path": "tests/test_app.py"}]}
    result = asyncio.run(service.cancel("wf"))
    assert result["status"] == "cancelled"
    assert "kept" in result["message"]


def test_list_marks_applied_generated_files_as_waiting_for_test_approval():
    class EditService:
        proposals = {"test-task": SimpleNamespace(status="applied", changes=[SimpleNamespace(status="applied")])}

    service = AutonomousTestingService(SimpleNamespace(), SimpleNamespace(), EditService(), SimpleNamespace())
    service._workflows["wf"] = {
        "workflow_id": "wf", "workspace_id": "workspace", "conversation_id": "conversation",
        "proposal_task_id": "test-task", "status": "awaiting_approval",
    }
    result = service.list_workflows("workspace", "conversation")
    assert result[0]["status"] == "awaiting_test_approval"
    assert result[0]["files_applied"] is True


def test_report_uses_runner_output_as_execution_evidence():
    report = AutonomousTestingService._report(
        {"test_cases": [{"name": "one"}, {"name": "two"}]},
        [{"status": "passed", "path": "tests/test_login.py", "output": "2 passed in 0.01s"}],
    )
    assert report["test_cases_generated"] == 2
    assert report["tests_executed"] == 2
    assert report["passed_tests"] == 2
    assert report["execution_evidence"][0]["path"] == "tests/test_login.py"


def test_propose_never_replaces_an_existing_test_file():
    class Workspace:
        def root_for(self, _workspace_id):
            return Path.cwd()

        def read_file(self, _workspace_id, path):
            if path == "login.py":
                return "def login(): pass\n", "hash"
            if path == "tests/test_login.py":
                return "# user-authored test\n", "hash"
            raise FileNotFoundError(path)

    class TestExplorer:
        def discover(self, _workspace_id):
            return {"framework": "pytest", "runner_available": True}

    class EditService:
        def register(self, _proposal):
            raise AssertionError("existing tests must not be proposed for replacement")

    class Gateway:
        async def complete(self, *_args, **_kwargs):
            return SimpleNamespace(
                content=json.dumps({"test_files": [{"path": "tests/test_login.py", "content": "replacement"}], "test_cases": []}),
                model_used="mock", usage=SimpleNamespace(model_dump=lambda: {}), latency_ms=1,
            )

    service = AutonomousTestingService(Workspace(), TestExplorer(), EditService(), Gateway())
    result = asyncio.run(service.propose(workspace_id="workspace", changed_paths=["login.py"], requirement="validate login"))
    assert result["status"] == "generation_failed"
    assert "No safe test file" in result["message"]


def test_bootstrap_framework_uses_source_language_when_no_project_runner_exists():
    assert AutonomousTestingService._bootstrap_framework(["UI/login.html"]) == "node"
    assert AutonomousTestingService._bootstrap_framework(["src/service.py"]) == "pytest"
    assert AutonomousTestingService._bootstrap_framework(["src/service.rs"]) is None


def test_propose_bootstraps_pytest_when_workspace_has_no_test_configuration():
    class Workspace:
        def root_for(self, _workspace_id):
            return Path.cwd()

        def read_file(self, _workspace_id, path):
            if path == "login.py":
                return "def login(username): return bool(username)\n", "hash"
            raise FileNotFoundError(path)

    class TestExplorer:
        def discover(self, _workspace_id):
            return {"framework": "unknown", "runner_available": False}

    class EditService:
        def register(self, proposal):
            self.proposal = proposal

    class Gateway:
        async def complete(self, *_args, **_kwargs):
            return SimpleNamespace(
                content=json.dumps({"test_files": [{"path": "tests/test_login.py", "content": "def test_login(): assert True\n"}], "test_cases": [{"name": "login"}]}),
                model_used="mock", usage=SimpleNamespace(model_dump=lambda: {}), latency_ms=1,
            )

    edits = EditService()
    service = AutonomousTestingService(Workspace(), TestExplorer(), edits, Gateway())
    result = asyncio.run(service.propose(workspace_id="workspace", changed_paths=["login.py"]))
    assert result["framework"] == "pytest"
    assert result["status"] == "awaiting_approval"
    assert edits.proposal.changes[0].path == "tests/test_login.py"
