import sqlite3

from backend.services.run_store import RunStore
from backend.worker import _allow_model_fallback


def _state(run_id: str = "run-1", status: str = "running") -> dict:
    return {
        "task_id": run_id,
        "workspace_id": "workspace-1",
        "workspace_path": "C:/synthetic-workspace",
        "task": "Update the example",
        "status": status,
        "progress": [],
    }


def test_run_store_uses_wal_and_replays_events(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    store.save_state(_state())
    first = store.append_event("run-1", "started", {"step": 1})
    second = store.append_event("run-1", "reading", {"path": "main.py"})

    with sqlite3.connect(tmp_path / "runs.sqlite3") as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"

    assert [item["seq"] for item in store.events("run-1")] == [first, second]
    assert store.events("run-1", after=first)[0]["type"] == "reading"


def test_action_journal_is_exactly_once(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    store.save_state(_state())
    assert store.start_action("action-1", "run-1", "edit_file", {"path": "main.py"}) is None
    store.finish_action("action-1", "done", {"ok": True, "path": "main.py"})

    replay = store.start_action("action-1", "run-1", "edit_file", {"path": "main.py"})
    assert replay == {"status": "done", "result": {"ok": True, "path": "main.py"}}
    assert len(store.actions("run-1")) == 1


def test_checkpoint_restores_latest_staged_state(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    store.save_state(_state())
    store.checkpoint("run-1", "tool:edit_file", 4, {"main.py": {"type": "modify", "content": "print(1)"}})
    store.checkpoint("run-1", "tool:finish", 6, {"main.py": {"type": "modify", "content": "print(2)"}})

    assert store.latest_staged("run-1")["main.py"]["content"] == "print(2)"


def test_run_store_redacts_nested_secrets(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    state = _state()
    state["context"] = {"text": "GROQ_API_KEY=gsk_live_secret_value"}
    store.save_state(state)

    saved = store.get_state("run-1")
    assert saved is not None
    assert "gsk_live_secret_value" not in saved["context"]["text"]


def test_set_status_updates_serialized_state_for_recovery_and_api_reads(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    store.save_state(_state())

    store.set_status("run-1", "queued", phase="requeued after worker crash")

    state = store.get_state("run-1")
    assert state is not None
    assert state["status"] == "queued"
    assert state["phase"] == "requeued after worker crash"
    assert store.status("run-1") == "queued"


def test_worker_persists_explicit_model_without_fallback_policy():
    assert _allow_model_fallback({"model_profile": "sonnet", "allow_model_fallback": False}) is False
    assert _allow_model_fallback({"model_profile": "auto", "allow_model_fallback": True}) is True
    assert _allow_model_fallback({"model_profile": "sonnet"}) is False
