"""Twenty-minute in-process offline Edit Mode lifecycle workload.

All workspaces and SQLite/checkpoint files are temporary. MockProvider is
mandatory; this script makes no network calls and stores only aggregate stats.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

os.environ["MANTIS_OFFLINE_MODE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.main import create_app
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration-seconds", type=int, default=20 * 60)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.duration_seconds < 1:
        raise ValueError("duration-seconds must be positive")
    latencies: list[float] = []
    requests = successes = failures = restarts = 0
    unexpected_restarts = duplicate_applications = lost_proposals = 0
    memory_samples: list[int] = []
    started = time.perf_counter()
    tracemalloc.start()

    def new_client(directory: Path) -> TestClient:
        gateway = ModelGateway(MockProvider(), settings=Settings(model_max_retries=0))
        app = create_app(
            settings=Settings(model_max_retries=0), gateway=gateway,
            conversation_db_path=directory / "conversations.sqlite3",
            checkpoint_storage_path=directory / "checkpoints.json",
            edit_proposal_db_path=directory / "proposals.sqlite3",
            agent_task_db_path=directory / "agent-tasks.sqlite3",
            run_db_path=directory / "runs.sqlite3",
            code_index_db_path=directory / "code-index.sqlite3",
            history_storage_path=directory / "history",
            diagnostics_path=directory / "diagnostics.jsonl",
            memory_db_path=directory / "memory.sqlite3",
        )
        return TestClient(app, headers={"Origin": "http://127.0.0.1:5173", "X-Development-Token": app.state.session_token})

    def call(client: TestClient, method: str, path: str, *, json_body=None, expected=(200,)):
        nonlocal requests, successes, failures
        before = time.perf_counter()
        response = client.request(method, path, json=json_body)
        latencies.append((time.perf_counter() - before) * 1000)
        requests += 1
        if response.status_code in expected:
            successes += 1
        else:
            failures += 1
            print(f"unexpected {method} {path}: {response.status_code}", flush=True)
        return response

    with tempfile.TemporaryDirectory(prefix="mantis-13b-stability-") as temporary:
        base = Path(temporary)
        root_a, root_b, data = base / "workspace-a", base / "workspace-b", base / "runtime"
        root_a.mkdir(); root_b.mkdir(); data.mkdir()
        (root_a / "README.md").write_text("Temporary offline Mantis stability workspace.\n", encoding="utf-8")
        (root_a / "main.py").write_text("print('stable')\n", encoding="utf-8")
        (root_b / "README.md").write_text("Second isolated temporary workspace.\n", encoding="utf-8")
        client = new_client(data)
        with client:
            opened = call(client, "POST", "/api/v1/development/workspaces/open", json_body={"workspace_path": str(root_a), "trusted": True})
            workspace_id = opened.json()["workspace_id"]
            conversation = call(client, "POST", "/api/v1/development/conversations", json_body={"title": "offline stability", "workspace_id": workspace_id})
            conversation_id = conversation.json()["conversation_id"]
            cycle = 0
            pending_for_restart: tuple[str, str] | None = None
            next_report = 60
            while time.perf_counter() - started < args.duration_seconds:
                cycle += 1
                call(client, "GET", "/api/v1/development/health")
                if cycle % 3 == 0:
                    call(client, "GET", f"/api/v1/development/workspaces/{workspace_id}/index")
                if cycle % 20 == 0:
                    other = call(client, "POST", "/api/v1/development/workspaces/open", json_body={"workspace_path": str(root_b), "trusted": True})
                    call(client, "GET", f"/api/v1/development/workspaces/{other.json()['workspace_id']}/index")
                    workspace_id = call(client, "POST", "/api/v1/development/workspaces/open", json_body={"workspace_path": str(root_a), "trusted": True}).json()["workspace_id"]
                    conversation = call(client, "POST", "/api/v1/development/conversations", json_body={"title": f"stability {cycle}", "workspace_id": workspace_id})
                    conversation_id = conversation.json()["conversation_id"]
                if cycle % 8 == 1:
                    mode, task = ("ask", "Explain this temporary project in one sentence.") if (cycle // 8) % 2 == 0 else ("plan", "Plan a small safe change to the temporary project.")
                    call(client, "POST", "/api/v1/development/chat", json_body={"task_id": f"{mode}-{cycle}", "task": task, "mode": mode, "workspace_id": workspace_id, "conversation_id": conversation_id})
                if cycle % 30 == 6:
                    task_id = f"stability-edit-{cycle}"
                    request_text = "Create calculator.py with addition, subtraction, multiplication and division. Handle division by zero."
                    proposed = call(client, "POST", "/api/v1/development/edit/propose", json_body={"task_id": task_id, "task": request_text, "workspace_id": workspace_id, "conversation_id": conversation_id})
                    if proposed.status_code == 200:
                        if cycle % 60 == 6:
                            pending_for_restart = (task_id, conversation_id)
                        else:
                            applied = call(client, "POST", f"/api/v1/development/edit/{task_id}/apply", json_body={"proposal_id": proposed.json()["change_set_id"], "workspace_id": workspace_id, "conversation_id": conversation_id})
                            if applied.status_code == 200:
                                undone = call(client, "POST", f"/api/v1/development/edit/{task_id}/undo", json_body={"proposal_id": proposed.json()["change_set_id"], "workspace_id": workspace_id, "conversation_id": conversation_id})
                                duplicate_applications += int(undone.status_code != 200)
                    else:
                        failures += 1

                elapsed = time.perf_counter() - started
                if restarts < 2 and elapsed >= args.duration_seconds * (restarts + 1) / 3:
                    if pending_for_restart:
                        restarted_task, restarted_conversation = pending_for_restart
                    client.close()
                    del client
                    gc.collect()
                    restarts += 1
                    client = new_client(data)
                    client.__enter__()
                    reopened = call(client, "POST", "/api/v1/development/workspaces/open", json_body={"workspace_path": str(root_a), "trusted": True})
                    workspace_id = reopened.json()["workspace_id"]
                    if pending_for_restart:
                        recovered = call(client, "GET", f"/api/v1/development/edit?workspace_id={workspace_id}&conversation_id={restarted_conversation}")
                        if not recovered.json() or recovered.json()[0]["task_id"] != restarted_task:
                            lost_proposals += 1
                        else:
                            call(client, "POST", f"/api/v1/development/edit/{restarted_task}/reject", json_body={"workspace_id": workspace_id, "conversation_id": restarted_conversation, "proposal_id": recovered.json()[0]["change_set_id"]})
                        pending_for_restart = None
                    conversation_id = call(client, "POST", "/api/v1/development/conversations", json_body={"title": f"restarted {restarts}", "workspace_id": workspace_id}).json()["conversation_id"]
                _, peak = tracemalloc.get_traced_memory()
                memory_samples.append(peak)
                if elapsed >= next_report:
                    print(f"stability elapsed={int(elapsed)}s cycles={cycle} requests={requests} failures={failures}", flush=True)
                    next_report += 60
                time.sleep(1)
            client.close()
            del client
            gc.collect()
            time.sleep(0.5)

    elapsed = time.perf_counter() - started
    ordered = sorted(latencies)
    p95 = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))] if ordered else 0
    _, peak_memory = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    result = {
        "mode": "offline_mockprovider_only",
        "duration_seconds": round(elapsed, 2), "cycles": cycle,
        "requests": requests, "successful_requests": successes, "failed_requests": failures,
        "average_latency_ms": round(statistics.fmean(latencies), 3) if latencies else 0,
        "p95_latency_ms": round(p95, 3), "max_latency_ms": round(max(latencies, default=0), 3),
        "peak_traced_memory_bytes": peak_memory,
        "memory_sample_min_bytes": min(memory_samples, default=0), "memory_sample_max_bytes": max(memory_samples, default=0),
        "intentional_backend_restarts": restarts, "unexpected_restarts": unexpected_restarts,
        "duplicate_application_failures": duplicate_applications, "lost_pending_proposals": lost_proposals,
        "orphan_processes": "not applicable: in-process TestClient backend",
        "live_provider_calls": 0, "api_spending_usd": 0,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if failures == 0 and lost_proposals == 0 and duplicate_applications == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
