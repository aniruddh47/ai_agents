import hashlib

from backend.services.agent_insights_service import AgentInsightsService
from backend.services.project_memory_service import ProjectMemoryService


def test_memory_retrieval_is_relevant_and_invalidates_changed_sources(tmp_path):
    source = tmp_path / "src" / "cache.ts"
    source.parent.mkdir()
    source.write_text("export const cache = true;\n", encoding="utf-8")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    memory = ProjectMemoryService(tmp_path / "memory.sqlite3")
    memory.append("profile-a", tmp_path, "Decision: keep the React query cache in src/cache.ts", source_hashes={"src/cache.ts": source_hash})
    memory.append("profile-a", tmp_path, "Decision: PostgreSQL migrations are managed by Alembic")

    relevant = memory.retrieve("profile-a", tmp_path, "React cache", max_chars=500)
    assert "React query cache" in relevant["content"]
    assert "PostgreSQL" not in relevant["content"]
    assert memory.retrieve("profile-b", tmp_path, "React cache")["content"] == ""

    source.write_text("export const cache = false;\n", encoding="utf-8")
    stale = memory.retrieve("profile-a", tmp_path, "React cache")
    assert "React query cache" not in stale["content"]


def test_task_history_and_metrics_are_isolated_and_evidence_based(tmp_path):
    service = AgentInsightsService(tmp_path / "insights.sqlite3")
    workspace = tmp_path / "project"
    workspace.mkdir()
    service.record("profile-a", workspace, {
        "task_id": "task-1", "task": "Add a feature", "plan": "Added feature", "status": "applied",
        "started_at": "2026-12-14T00:00:00+00:00", "latency_ms": 1250, "execution_ms": 500,
        "repair_attempts": 1, "usage": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100},
        "model_calls": 2, "tool_calls": 4, "failed_tool_calls": 1, "api_failures": 0,
        "modified_files": ["src/feature.py"], "verification_status": "passed",
        "verification_attempts": [{"name": "pytest", "status": "success", "exit_code": 0, "duration_ms": 500}],
        "command_result": {"command": ["pytest", "-q"], "exit_code": 0, "stdout": "2 passed", "stderr": ""},
    })

    metrics = service.metrics("profile-a", workspace)
    assert metrics["total_tasks"] == 1
    assert metrics["completion_rate"] == 1
    assert metrics["test_pass_rate"] == 1
    assert metrics["retry_count"] == 1
    assert metrics["token_usage"]["total_tokens"] == 100
    task = service.get_task("profile-a", workspace, "task-1")
    assert task["modified_files"] == ["src/feature.py"]
    assert task["command_result"]["stdout"] == "2 passed"
    assert task["evaluation"]["code_correctness"] == "supported_by_passing_checks"
    assert "RELEVANT PROJECT TASK HISTORY" in service.related_context("profile-a", workspace, "feature")
    assert service.list_tasks("profile-b", workspace) == []


def test_evaluation_does_not_claim_correctness_without_actual_passed_checks():
    evaluation = AgentInsightsService.evaluate({"status": "applied", "verification_status": "skipped"})
    assert evaluation["requirements_completed"] is True
    assert evaluation["code_correctness"] == "not_verified"
    assert evaluation["project_compatibility"] == "not_verified"


def test_evaluation_counts_checks_separately_from_tests():
    evaluation = AgentInsightsService.evaluate({
        "status": "failed", "verification_status": "failed",
        "verification_attempts": [
            {"name": "frontend build", "command": ["npm", "run", "build"], "status": "success", "exit_code": 0},
            {"name": "frontend lint", "command": ["npm", "run", "lint"], "status": "failed", "exit_code": 1},
        ],
    })
    assert evaluation["checks_passed"] == 1
    assert evaluation["checks_failed"] == 1
    assert evaluation["tests_passed"] == 0
    assert evaluation["tests_failed"] == 0
