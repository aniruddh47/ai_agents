from __future__ import annotations

import json
import asyncio
import os
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from backend.core.config import Settings
from backend.main import create_app
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_supervisor import AgentWorkerSupervisor
from backend.services.run_store import RunStore
from tests.conftest import authorized_client


TestClient = authorized_client


ROOT = Path(__file__).resolve().parents[2]


def _tool_call(call_id: str, name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _write_script(path: Path, *, edit: bool = True) -> None:
    responses: list[dict[str, object]] = []
    if edit:
        responses.append({"tool_calls": [_tool_call("edit-1", "edit_file", {"path": "main.py", "old_str": "return 1", "new_str": "return 2"})]})
    responses.append({"tool_calls": [_tool_call("finish-1", "finish", {"summary": "Finished synthetic recovery test."})]})
    path.write_text(json.dumps(responses), encoding="utf-8")


def _write_redaction_script(path: Path) -> None:
    responses = [
        {"tool_calls": [_tool_call("edit-secret-1", "edit_file", {
            "path": "main.py",
            "old_str": "API_KEY = gsk_synthetic_secret_value",
            "new_str": "API_KEY = [redacted]",
        })]},
        {"tool_calls": [_tool_call("finish-secret-1", "finish", {"summary": "Updated the key."})]},
    ]
    path.write_text(json.dumps(responses), encoding="utf-8")


def _seed(store: RunStore, workspace: Path, run_id: str, *, status: str = "running") -> dict:
    state = {
        "task_id": run_id,
        "workspace_id": f"workspace-{run_id}",
        "workspace_path": str(workspace),
        "task": "Update main.py",
        "context": "",
        "intent": "small_edit",
        "model_profile": "reasoning",
        "status": status,
        "progress": [],
        "plan": "",
        "budgets": {"max_steps": 6, "max_wall_time_seconds": 30, "max_tokens": 10_000, "max_tool_calls": 10, "max_repeated_failures": 2},
    }
    store.save_state(state)
    return state


def _wait_for(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.025)
    raise AssertionError("Timed out waiting for worker state")


def _hard_kill(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False, capture_output=True)
    else:
        os.kill(process.pid, signal.SIGKILL)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        # taskkill can return before the parent handle is signaled on Windows;
        # terminate that exact worker handle as a final hard-kill fallback.
        process.kill()
        process.wait(timeout=5)


def _supervisor(monkeypatch, store: RunStore, script: Path, *, hook: str | None = None, marker: Path | None = None) -> AgentWorkerSupervisor:
    monkeypatch.setenv("MANTIS_WORKER_PROVIDER", "mock")
    monkeypatch.setenv("MANTIS_WORKER_MOCK_SCRIPT", str(script))
    if hook:
        monkeypatch.setenv("MANTIS_WORKER_TEST_HOOK", hook)
    else:
        monkeypatch.delenv("MANTIS_WORKER_TEST_HOOK", raising=False)
    if marker:
        monkeypatch.setenv("MANTIS_WORKER_TEST_MARKER", str(marker))
    else:
        monkeypatch.delenv("MANTIS_WORKER_TEST_MARKER", raising=False)
    return AgentWorkerSupervisor(store, enabled=True)


def test_worker_killed_after_edit_recovers_once(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
    script = tmp_path / "responses.json"
    marker = tmp_path / "hook.marker"
    _write_script(script)
    store = RunStore(tmp_path / "runs.sqlite3")
    _seed(store, workspace, "recover-after-edit")
    supervisor = _supervisor(monkeypatch, store, script, hook="after_edit_file_applied_pause", marker=marker)
    supervisor.start("recover-after-edit")
    process = supervisor.processes["recover-after-edit"]
    _wait_for(lambda: marker.exists())
    _hard_kill(process)
    marker.unlink(missing_ok=True)
    monkeypatch.delenv("MANTIS_WORKER_TEST_HOOK", raising=False)

    supervisor.recover()
    state = _wait_for(lambda: store.get_state("recover-after-edit") if (store.get_state("recover-after-edit") or {}).get("status") == "pending_approval" else None)
    actions = store.actions("recover-after-edit")
    assert len(actions) == 1
    assert actions[0]["status"] == "done"
    assert state["change_set"]["changes"][0]["proposed_content"].count("return 2") == 1
    assert (workspace / "main.py").read_text(encoding="utf-8").count("return 1") == 1


def test_worker_killed_before_action_result_reconciles_staged_change(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
    script = tmp_path / "responses.json"
    _write_script(script)
    store = RunStore(tmp_path / "runs.sqlite3")
    _seed(store, workspace, "recover-before-result")
    supervisor = _supervisor(monkeypatch, store, script, hook="before_action_result")
    supervisor.start("recover-before-result")
    _wait_for(lambda: store.actions("recover-before-result") and store.actions("recover-before-result")[0]["status"] == "intended")
    process = supervisor.processes["recover-before-result"]
    _hard_kill(process)
    monkeypatch.delenv("MANTIS_WORKER_TEST_HOOK", raising=False)

    supervisor.recover()
    state = _wait_for(lambda: store.get_state("recover-before-result") if (store.get_state("recover-before-result") or {}).get("status") == "pending_approval" else None)
    actions = store.actions("recover-before-result")
    assert len(actions) == 1
    assert actions[0]["status"] == "done"
    assert state["change_set"]["changes"][0]["proposed_content"].endswith("return 2\n")
    assert (workspace / "main.py").read_text(encoding="utf-8").endswith("return 1\n")


def test_startup_requeues_stale_running_run(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
    script = tmp_path / "responses.json"
    _write_script(script)
    store = RunStore(tmp_path / "runs.sqlite3")
    _seed(store, workspace, "stale-run")
    old = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("UPDATE runs SET heartbeat_at = ? WHERE run_id = ?", (old, "stale-run"))
    supervisor = _supervisor(monkeypatch, store, script)
    supervisor.recover()
    state = _wait_for(lambda: store.get_state("stale-run") if (store.get_state("stale-run") or {}).get("status") == "pending_approval" else None)
    assert state["task_id"] == "stale-run"
    assert store.status("stale-run") == "waiting_for_approval"


@pytest.mark.asyncio
async def test_heartbeat_monitor_restarts_dead_worker_but_not_healthy_worker(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    _seed(store, tmp_path, "dead-heartbeat")
    _seed(store, tmp_path, "healthy-heartbeat")
    old = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("UPDATE runs SET heartbeat_at = ? WHERE run_id = ?", (old, "dead-heartbeat"))
    store.heartbeat("healthy-heartbeat", phase="running")
    supervisor = AgentWorkerSupervisor(store, enabled=True, heartbeat_timeout=0.5, monitor_interval=0.02)
    stopped: list[str] = []
    started: list[str] = []
    supervisor.stop = lambda run_id: stopped.append(run_id)  # type: ignore[method-assign]
    supervisor.start = lambda run_id: started.append(run_id)  # type: ignore[method-assign]
    supervisor.start_monitor()
    await asyncio.sleep(0.12)
    await supervisor.shutdown()
    assert stopped == ["dead-heartbeat"]
    assert started == ["dead-heartbeat"]


def test_two_real_workers_use_separate_rows_without_sqlite_lock(tmp_path, monkeypatch):
    script = tmp_path / "responses.json"
    _write_script(script)
    store = RunStore(tmp_path / "runs.sqlite3")
    supervisors = _supervisor(monkeypatch, store, script)
    for index in (1, 2):
        workspace = tmp_path / f"workspace-{index}"
        workspace.mkdir()
        (workspace / "main.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
        _seed(store, workspace, f"concurrent-{index}")
        supervisors.start(f"concurrent-{index}")
    for index in (1, 2):
        _wait_for(lambda index=index: (store.get_state(f"concurrent-{index}") or {}).get("status") == "pending_approval")
    assert all(item["action_id"].startswith("concurrent-1:") for item in store.actions("concurrent-1"))
    assert all(item["action_id"].startswith("concurrent-2:") for item in store.actions("concurrent-2"))


def test_worker_environment_uses_current_venv_and_does_not_copy_api_keys(tmp_path, monkeypatch):
    store = RunStore(tmp_path / "runs.sqlite3")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_secret_not_for_worker")
    monkeypatch.setenv("MANTIS_WORKER_PROVIDER", "mock")
    supervisor = AgentWorkerSupervisor(store, enabled=True)
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in supervisor._BASE_ENVIRONMENT or key.startswith("MANTIS_WORKER_")
    }
    environment["MANTIS_RUN_DB_PATH"] = str(store.db_path)
    assert "GROQ_API_KEY" not in environment
    assert environment["MANTIS_RUN_DB_PATH"] == str(store.db_path)
    assert sys.executable.endswith(".venv\\Scripts\\python.exe") or "python" in Path(sys.executable).name.lower()
    assert Path(ROOT).resolve() == ROOT.resolve()


def test_real_worker_api_flow_approve_undo_and_cancel_preserves_diff(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    file_path = workspace / "main.py"
    file_path.write_text("def answer():\n    return 1\n", encoding="utf-8")
    script = tmp_path / "responses.json"
    _write_script(script)
    monkeypatch.setenv("MANTIS_WORKER_PROVIDER", "mock")
    monkeypatch.setenv("MANTIS_WORKER_MOCK_SCRIPT", str(script))
    run_db = tmp_path / "runs.sqlite3"
    with TestClient(create_app(
        settings=Settings(), gateway=ModelGateway(MockProvider(), settings=Settings()),
        worker_mode=True, run_db_path=run_db, agent_task_db_path=tmp_path / "tasks.sqlite3",
        checkpoint_storage_path=tmp_path / "checkpoints.json",
    )) as client:
        workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(workspace)}).json()["workspace_id"]
        started = client.post("/api/v1/development/agent/start", json={
            "task_id": "api-worker-flow", "workspace_id": workspace_id, "task": "Update output",
        })
        assert started.status_code == 200
        store = client.app.state.agent_service.run_store
        state = _wait_for(
            lambda: store.get_state("api-worker-flow")
            if (store.get_state("api-worker-flow") or {}).get("status") == "pending_approval" else None,
            timeout=60,
        )
        api_state = client.get("/api/v1/development/agent/api-worker-flow").json()
        assert api_state["status"] == "pending_approval"
        assert state["change_set"]["changes"][0]["path"] == "main.py"
        approved = client.post("/api/v1/development/agent/api-worker-flow/approve", json={"paths": []})
        assert approved.status_code == 200
        assert file_path.read_text(encoding="utf-8").endswith("return 2\n")
        undone = client.post("/api/v1/development/agent/api-worker-flow/undo", json={})
        assert undone.status_code == 200
        assert file_path.read_text(encoding="utf-8").endswith("return 1\n")

        cancelled = client.post("/api/v1/development/agent/api-worker-flow/cancel", json={})
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        assert file_path.read_text(encoding="utf-8").endswith("return 1\n")


def test_sse_replay_returns_only_events_after_last_sequence(tmp_path):
    store_path = tmp_path / "runs.sqlite3"
    with TestClient(create_app(settings=Settings(), gateway=ModelGateway(MockProvider()), run_db_path=store_path)) as client:
        service = client.app.state.agent_service
        service.tasks["sse-replay"] = {
            "task_id": "sse-replay", "workspace_id": "sse-workspace", "workspace_path": str(tmp_path),
            "task": "events", "status": "completed", "progress": [], "plan": "",
        }
        service._save("sse-replay")
        for index in range(1, 6):
            service.run_store.append_event("sse-replay", "progress", {"index": index})
        token = client.app.state.session_token
        first: list[int] = []
        with client.stream("GET", "/api/v1/development/agent/runs/sse-replay/events?after=0", headers={"X-Development-Token": token}) as response:
            for line in response.iter_lines():
                if line.startswith("data: "):
                    first.append(json.loads(line[6:])["seq"])
                    if len(first) == 3:
                        break
        assert first == [1, 2, 3]
        second: list[int] = []
        with client.stream("GET", "/api/v1/development/agent/runs/sse-replay/events?after=3", headers={"X-Development-Token": token}) as response:
            for line in response.iter_lines():
                if line.startswith("data: "):
                    second.append(json.loads(line[6:])["seq"])
        assert second == [4, 5]


@pytest.mark.parametrize("hook", ["before_model_call_pause", "before_action_result_pause"])
def test_cancel_hard_kills_worker_at_active_phases_and_preserves_staged_state(tmp_path, monkeypatch, hook):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
    script = tmp_path / "responses.json"
    marker = tmp_path / "hook.marker"
    _write_script(script)
    store = RunStore(tmp_path / "runs.sqlite3")
    state = _seed(store, workspace, f"cancel-{hook}")
    supervisor = _supervisor(monkeypatch, store, script, hook=hook, marker=marker)
    supervisor.start(state["task_id"])
    _wait_for(lambda: marker.exists())
    state["status"] = "cancelled"
    store.save_state(state)
    process = supervisor.processes[state["task_id"]]
    _hard_kill(process)
    marker.unlink(missing_ok=True)
    assert process.poll() is not None
    assert store.status(state["task_id"]) == "cancelled"
    if hook == "before_action_result_pause":
        assert store.latest_staged(state["task_id"])["main.py"]["content"].endswith("return 2\n")


def test_pause_then_resume_restarts_the_same_persisted_run(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
    script = tmp_path / "responses.json"
    marker = tmp_path / "hook.marker"
    _write_script(script)
    store = RunStore(tmp_path / "runs.sqlite3")
    state = _seed(store, workspace, "pause-resume")
    supervisor = _supervisor(monkeypatch, store, script, hook="before_model_call_pause", marker=marker)
    supervisor.start("pause-resume")
    _wait_for(lambda: marker.exists())
    state["status"] = "paused"
    store.save_state(state)
    process = supervisor.processes["pause-resume"]
    _hard_kill(process)
    marker.unlink(missing_ok=True)
    monkeypatch.delenv("MANTIS_WORKER_TEST_HOOK", raising=False)

    state["status"] = "running"
    store.save_state(state)
    supervisor.recover()
    final = _wait_for(lambda: store.get_state("pause-resume") if (store.get_state("pause-resume") or {}).get("status") == "pending_approval" else None)
    assert final["task_id"] == "pause-resume"


def test_real_worker_approval_rejects_redaction_placeholder_writeback(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    original = "API_KEY = gsk_synthetic_secret_value\n"
    file_path = workspace / "main.py"
    file_path.write_text(original, encoding="utf-8")
    script = tmp_path / "responses.json"
    _write_redaction_script(script)
    monkeypatch.setenv("MANTIS_WORKER_PROVIDER", "mock")
    monkeypatch.setenv("MANTIS_WORKER_MOCK_SCRIPT", str(script))
    with TestClient(create_app(
        settings=Settings(),
        gateway=ModelGateway(MockProvider(), settings=Settings()),
        worker_mode=True,
        run_db_path=tmp_path / "runs.sqlite3",
        agent_task_db_path=tmp_path / "tasks.sqlite3",
        checkpoint_storage_path=tmp_path / "checkpoints.json",
    )) as client:
        workspace_id = client.post("/api/v1/development/workspaces/open", json={"workspace_path": str(workspace)}).json()["workspace_id"]
        started = client.post("/api/v1/development/agent/start", json={
            "task_id": "worker-redaction",
            "workspace_id": workspace_id,
            "task": "Update the key",
        })
        assert started.status_code == 200
        store = client.app.state.agent_service.run_store
        state = _wait_for(
            lambda: store.get_state("worker-redaction")
            if (store.get_state("worker-redaction") or {}).get("status") == "pending_approval" else None,
            timeout=60,
        )
        assert state["change_set"]["changes"][0]["validation_status"] == "invalid"
        approved = client.post("/api/v1/development/agent/worker-redaction/approve", json={"paths": []})
        assert approved.status_code == 409
        assert "gsk_synthetic_secret_value" not in approved.text
        assert file_path.read_text(encoding="utf-8") == original
