"""Run the four Mantis parity scenarios against disposable workspaces.

This is an evaluation harness only. It deliberately does not patch files in
the repository under test and does not change production settings. Use
``--mode offline`` for MockProvider and ``--mode live`` for the configured
provider.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

# Running this file directly makes Python use ``scripts/`` as sys.path[0].
# Add the repository root for the evaluation harness only.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.config import Settings
from backend.main import create_app
from backend.providers.model_gateway import ModelGateway
from backend.providers.mock_provider import MockProvider
from backend.services.run_store import RunStore


def compact(value: Any) -> str:
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)[:1_600]
    return str(value)[:1_600]


class ScenarioRun:
    def __init__(self, mode: str, root: Path, *, scripted_responses: list[dict[str, Any] | Exception] | None = None, response_text: str = "Mock response", execution_engine: str | None = None, provider: MockProvider | None = None):
        self.mode = mode
        self.root = root
        self.logs: list[str] = []
        self.app = None
        self.client: TestClient | None = None
        self.workspace_id: str | None = None
        self.conversation_id: str | None = None
        self.scripted_responses = scripted_responses
        self.response_text = response_text
        self.execution_engine = execution_engine
        self.provider = provider

    def start(self, *, databases: Path | None = None) -> TestClient:
        databases = databases or self.root / ".db"
        databases.mkdir(parents=True, exist_ok=True)
        if self.mode == "offline":
            settings = Settings(
                anthropic_live_calls_enabled=False,
                allow_paid_models=False,
                anthropic_cross_provider_fallback=False,
                **({"MANTIS_AGENT_EXECUTION_ENGINE": self.execution_engine} if self.execution_engine else {}),
            )
            gateway = ModelGateway(self.provider or MockProvider(response_text=self.response_text, scripted_responses=self.scripted_responses), settings=settings)
        else:
            settings = Settings()
            gateway = None
        self.app = create_app(
            settings=settings,
            gateway=gateway,
            conversation_db_path=databases / "conversations.sqlite3",
            agent_task_db_path=databases / "tasks.sqlite3",
            run_db_path=databases / "runs.sqlite3",
            edit_proposal_db_path=databases / "edits.sqlite3",
            planning_db_path=databases / "plans.sqlite3",
            agent_execution_db_path=databases / "executions.sqlite3",
            checkpoint_storage_path=databases / "checkpoints.json",
            memory_db_path=databases / "memory.sqlite3",
            code_index_db_path=databases / "index.sqlite3",
            workspace_identity_path=databases / "workspace-identities.json",
        )
        self.client = TestClient(
            self.app,
            headers={
                "Origin": "http://127.0.0.1:5173",
                "X-Development-Token": self.app.state.session_token,
            },
        )
        self.client.__enter__()
        opened = self.call("POST", "/api/v1/development/workspaces/open", {"workspace_path": str(self.root), "trusted": True})
        if opened.status_code != 200:
            raise RuntimeError(f"workspace open failed: {opened.status_code} {opened.text}")
        self.workspace_id = opened.json()["workspace_id"]
        return self.client

    def stop(self) -> None:
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None

    def call(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        params: dict[str, Any] | None = None,
    ):
        if self.client is None:
            raise RuntimeError("scenario client is not running")
        response = self.client.request(method, path, json=payload, params=params)
        body = response.json() if response.headers.get("content-type", "").startswith("application/json") else response.text
        self.logs.append(f"{method} {path} -> {response.status_code}: {compact(body)}")
        return response

    def conversation(self, title: str) -> str:
        response = self.call("POST", "/api/v1/development/conversations", {"title": title, "workspace_id": self.workspace_id})
        if response.status_code != 200:
            raise RuntimeError(f"conversation create failed: {response.text}")
        self.conversation_id = response.json()["conversation_id"]
        return self.conversation_id

    def poll(self, path: str, *, terminal: set[str], timeout: float = 30, params: dict[str, Any] | None = None) -> dict[str, Any]:
        deadline = time.time() + timeout
        last: dict[str, Any] = {}
        while time.time() < deadline:
            response = self.call("GET", path, params=params)
            if response.status_code != 200:
                return {"status": "http_error", "body": response.text}
            last = response.json()
            if last.get("status") in terminal:
                return last
            time.sleep(0.05)
        return {**last, "status": "poll_timeout"}


def scenario_1(mode: str, base: Path) -> tuple[bool, list[str]]:
    root = base / "scenario-1"
    root.mkdir()
    (root / "calculator.py").write_text("def calculate(value):\n    return value + 1\n", encoding="utf-8")
    (root / "test_calculator.py").write_text("from calculator import calculate\n\ndef test_calculate():\n    assert calculate(2) == 5\n", encoding="utf-8")
    scripted_responses = None
    if mode == "offline":
        # The generic MockProvider intentionally does not invent AgentLoop
        # tool calls.  This script supplies the same explicit edit/finish
        # protocol used by the real agent, so S1 tests a real staged edit.
        scripted_responses = [
            {
                "tool_calls": [{
                    "id": "s1-edit",
                    "type": "function",
                    "function": {"name": "edit_file", "arguments": json.dumps({
                        "path": "calculator.py",
                        "old_str": "return value + 1",
                        "new_str": "return value + 3",
                    })},
                }],
            },
            {
                "tool_calls": [{
                    "id": "s1-finish",
                    "type": "function",
                    "function": {"name": "finish", "arguments": json.dumps({"summary": "Updated calculate and verified the failing test."})},
                }],
            },
        ]
    run = ScenarioRun(mode, root, scripted_responses=scripted_responses, execution_engine="legacy")
    try:
        run.start()
        run.conversation("Fix failing test")
        started = run.call("POST", "/api/v1/development/agent/start", {
            "task_id": "parity-s1",
            "workspace_id": run.workspace_id,
            "conversation_id": run.conversation_id,
            "task": "Fix the failing test in calculator.py by correcting calculate with the smallest required code change, then run the affected pytest test.",
            "current_file": "calculator.py",
        })
        state = run.poll("/api/v1/development/agent/parity-s1", terminal={"pending_approval", "pending_command", "completed", "failed", "applied", "awaiting_user"}) if started.status_code == 200 else {}
        for _ in range(4):
            if state.get("status") == "pending_approval":
                approved = run.call("POST", "/api/v1/development/agent/parity-s1/approve", {"paths": []})
                state = approved.json() if approved.status_code == 200 else state
            elif state.get("status") == "pending_command":
                command_approved = run.call("POST", "/api/v1/development/agent/parity-s1/command/approve")
                state = command_approved.json() if command_approved.status_code == 200 else state
            else:
                break
            state = run.poll("/api/v1/development/agent/parity-s1", terminal={"pending_approval", "pending_command", "completed", "failed", "applied", "awaiting_user"})
        verified = run.call("POST", "/api/v1/development/agent/parity-s1/verify", {"command": ["python", "-m", "pytest", "-q", "-p", "no:asyncio"], "timeout_seconds": 30}) if state.get("status") in {"applied", "pending_approval"} else None
        if verified is not None:
            verification_body = verified.json()
            run.logs.append(f"S1_VERIFY_EVIDENCE: {compact(verification_body.get('verification_evidence', []))}")
        final = run.poll("/api/v1/development/agent/parity-s1", terminal={"verified", "completed", "failed", "pending_approval", "pending_command", "applied"})
        passed = bool(verified and verified.status_code == 200 and final.get("verification_status") == "verified")
        run.logs.append(f"SCENARIO_RESULT: {'PASS' if passed else 'FAIL'}; final_status={final.get('status')}; verification={final.get('verification_status')}")
        return passed, run.logs
    except Exception as exc:
        run.logs.append(f"SCENARIO_RESULT: FAIL; exception={type(exc).__name__}: {exc}")
        return False, run.logs
    finally:
        run.stop()


def scenario_2(mode: str, base: Path) -> tuple[bool, list[str]]:
    root = base / "scenario-2"
    root.mkdir()
    run = ScenarioRun(mode, root, response_text="The change created example.py with add(a, b) returning a + b.", execution_engine="legacy")
    try:
        run.start()
        run.conversation("Undo and explain")
        proposal = run.call("POST", "/api/v1/development/edit/propose", {
            "task_id": "parity-s2-edit",
            "workspace_id": run.workspace_id,
            "conversation_id": run.conversation_id,
            "task": "Create a Python function addition in example.py",
        })
        applied = run.call("POST", "/api/v1/development/edit/parity-s2-edit/apply", {"paths": []}) if proposal.status_code == 200 else None
        real_edit_before_undo = (root / "example.py").exists()
        undo = run.call("POST", "/api/v1/development/chat", {
            # Undo resolves the applied checkpoint by task id.  Keep the
            # original edit task id while retaining the same conversation.
            "task_id": "parity-s2-edit",
            "task": "undo that",
            "mode": "ask",
            "workspace_id": run.workspace_id,
            "conversation_id": run.conversation_id,
        })
        explain = run.call("POST", "/api/v1/development/chat", {
            "task_id": "parity-s2-explain",
            "task": "explain the change",
            "mode": "ask",
            "workspace_id": run.workspace_id,
            "conversation_id": run.conversation_id,
        })
        restored = not (root / "example.py").exists()
        answer = explain.json().get("answer", "") if explain.status_code == 200 else ""
        has_explanation = bool(answer.strip()) and answer.strip() != "Mock response" and "example.py" in answer
        passed = bool(proposal.status_code == 200 and applied and applied.status_code == 200 and undo.status_code == 200 and restored and has_explanation)
        run.logs.append(f"OFFLINE_MOCK_EDIT: real_edit={real_edit_before_undo}; applied_status={applied.status_code if applied else None}")
        run.logs.append(f"SCENARIO_RESULT: {'PASS' if passed else 'FAIL'}; restored={restored}; explanation_chars={len(answer)}; actual_explanation={has_explanation}")
        return passed, run.logs
    except Exception as exc:
        run.logs.append(f"SCENARIO_RESULT: FAIL; exception={type(exc).__name__}: {exc}")
        return False, run.logs
    finally:
        run.stop()


def scenario_3(mode: str, base: Path) -> tuple[bool, list[str]]:
    root = base / "scenario-3"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "app.py").write_text("def app():\n    return 'ok'\n", encoding="utf-8")
    (root / "tests" / "test_app.py").write_text("def test_app():\n    assert True\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname = 'parity-fixture'\n", encoding="utf-8")
    run = ScenarioRun(mode, root, execution_engine="legacy")
    try:
        run.start()
        run.conversation("Multi-file plan")
        response = run.call("POST", "/api/v1/development/planning", {
            "task_id": "parity-s3",
            "workspace_id": run.workspace_id,
            "conversation_id": run.conversation_id,
            "request": "Plan a multi-file parking feature using src/app.py and tests/test_app.py. Add src/parking.py and define acceptance criteria: pytest passes and nearby parking results are returned.",
        })
        plan = response.json() if response.status_code == 200 else {}
        paths = set(plan.get("existing_files", [])) | set(plan.get("proposed_files", []))
        steps = plan.get("steps", [])
        has_real = {"src/app.py", "tests/test_app.py"}.issubset(paths)
        has_new = "src/parking.py" in paths
        has_acceptance = any("accept" in json.dumps(step).lower() or "pytest" in json.dumps(step).lower() for step in steps) or "accept" in str(plan.get("analysis_summary", "")).lower()
        passed = bool(response.status_code == 200 and has_real and has_new and has_acceptance and plan.get("status") == "AWAITING_APPROVAL")
        run.logs.append(f"SCENARIO_RESULT: {'PASS' if passed else 'FAIL'}; real_paths={has_real}; new_path={has_new}; acceptance_evidence={has_acceptance}; status={plan.get('status')}")
        return passed, run.logs
    except Exception as exc:
        run.logs.append(f"SCENARIO_RESULT: FAIL; exception={type(exc).__name__}: {exc}")
        return False, run.logs
    finally:
        run.stop()


def scenario_4(mode: str, base: Path) -> tuple[bool, list[str]]:
    root = base / "scenario-4"
    root.mkdir()
    (root / "test_smoke.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
    databases = root / ".db"
    first = ScenarioRun(mode, root, execution_engine="legacy")
    second: ScenarioRun | None = None
    try:
        first.start(databases=databases)
        first.conversation("Restart and resume")
        plan_response = first.call("POST", "/api/v1/development/planning", {
            "task_id": "parity-s4-plan",
            "workspace_id": first.workspace_id,
            "conversation_id": first.conversation_id,
            "request": "Run tests in this repository and verify the result.",
        })
        plan = plan_response.json()
        decision = {"workspace_id": first.workspace_id, "conversation_id": first.conversation_id, "revision": plan["revision"], "content_hash": plan["content_hash"]}
        approved = first.call("POST", f"/api/v1/development/planning/{plan['plan_id']}/approve", decision)
        execution = first.call("POST", f"/api/v1/development/planning/{plan['plan_id']}/execute", decision)
        execution_id = execution.json().get("execution_id") if execution.status_code == 200 else None
        first.stop()
        second = ScenarioRun(mode, root, execution_engine="legacy")
        second.start(databases=databases)
        resumed_state = second.call(
            "GET",
            f"/api/v1/development/executions/{execution_id}",
            params={"workspace_id": second.workspace_id, "conversation_id": first.conversation_id},
        ) if execution_id else None
        body = resumed_state.json() if resumed_state and resumed_state.status_code == 200 else {}
        second.logs.append(
            "S4_SCOPE: "
            f"before_workspace={first.workspace_id}; after_workspace={second.workspace_id}; "
            f"conversation={first.conversation_id}; execution_workspace={body.get('workspace_id')}; "
            f"execution_conversation={body.get('conversation_id')}"
        )
        safe_restart = body.get("status") in {"PAUSED", "WAITING_FOR_APPROVAL", "FAILED", "COMPLETED"}
        resumed = False
        if body.get("status") == "PAUSED":
            resumed_response = second.call(
                "POST",
                f"/api/v1/development/executions/{execution_id}/resume",
                {"workspace_id": second.workspace_id, "conversation_id": first.conversation_id},
            )
            resumed = resumed_response.status_code == 200
        passed = bool(approved.status_code == 200 and execution.status_code == 200 and safe_restart and resumed)
        second.logs.append(f"SCENARIO_RESULT: {'PASS' if passed else 'FAIL'}; restart_status={body.get('status')}; resumed={resumed}")
        return passed, first.logs + second.logs
    except Exception as exc:
        logs = first.logs + (second.logs if second else [])
        logs.append(f"SCENARIO_RESULT: FAIL; exception={type(exc).__name__}: {exc}")
        return False, logs
    finally:
        first.stop()
        if second:
            second.stop()


class BlockingAgentLoopProvider(MockProvider):
    """Block the first AgentLoop model call so restart happens mid-execution."""

    def __init__(self, scripted_responses: list[dict[str, Any] | Exception]):
        super().__init__(scripted_responses=scripted_responses)
        self.entered = threading.Event()
        self._blocked = False

    async def complete(self, request):
        is_agent_loop = any(
            isinstance(message, dict)
            and str(message.get("content", "")).startswith("Task:\n")
            and "Planning only" not in str(message.get("content", ""))
            for message in request.messages
        )
        if is_agent_loop and not self._blocked:
            self._blocked = True
            self.entered.set()
            await asyncio.Future()
        return await super().complete(request)


def scenario_4_agent_loop(mode: str, base: Path) -> tuple[bool, list[str]]:
    """AgentLoop restart parity: block a provider call, restart, then resume once."""
    if mode != "offline":
        return False, ["SCENARIO_RESULT: FAIL; S4_AGENT_LOOP requires offline scripted provider"]
    root = base / "scenario-4-agent-loop"
    root.mkdir()
    (root / "test_smoke.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
    databases = root / ".db"
    finish = {"tool_calls": [{"id": "s4-finish", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"summary": "Restarted and resumed."})}}]}
    provider = BlockingAgentLoopProvider([finish])
    first = ScenarioRun(mode, root, execution_engine="agent_loop", provider=provider)
    second: ScenarioRun | None = None
    try:
        first.start(databases=databases)
        first.conversation("AgentLoop restart and resume")
        plan_response = first.call("POST", "/api/v1/development/planning", {
            "task_id": "parity-s4-agent-loop-plan",
            "workspace_id": first.workspace_id,
            "conversation_id": first.conversation_id,
            "request": "Run tests in this repository and verify the result.",
        })
        plan = plan_response.json()
        decision = {"workspace_id": first.workspace_id, "conversation_id": first.conversation_id, "revision": plan["revision"], "content_hash": plan["content_hash"]}
        approved = first.call("POST", f"/api/v1/development/planning/{plan['plan_id']}/approve", decision)
        execution = first.call("POST", f"/api/v1/development/planning/{plan['plan_id']}/execute", decision)
        execution_id = execution.json().get("execution_id") if execution.status_code == 200 else None
        blocked = bool(execution_id and provider.entered.wait(5))
        first.stop()

        second = ScenarioRun(mode, root, execution_engine="agent_loop", scripted_responses=[finish])
        second.start(databases=databases)
        state_response = second.call("GET", f"/api/v1/development/executions/{execution_id}", params={"workspace_id": second.workspace_id, "conversation_id": first.conversation_id}) if execution_id else None
        paused = state_response.json() if state_response and state_response.status_code == 200 else {}
        resumed_response = second.call("POST", f"/api/v1/development/executions/{execution_id}/resume", {"workspace_id": second.workspace_id, "conversation_id": first.conversation_id}) if paused.get("status") == "PAUSED" else None
        final = second.poll(f"/api/v1/development/executions/{execution_id}", terminal={"COMPLETED", "FAILED", "BLOCKED", "CANCELLED"}, params={"workspace_id": second.workspace_id, "conversation_id": first.conversation_id}) if resumed_response and resumed_response.status_code == 200 else {}
        messages = RunStore(databases / "runs.sqlite3").messages(execution_id) if execution_id else []
        finish_assistant_calls = sum(1 for item in messages if item.get("role") == "assistant" for call in item.get("message", {}).get("tool_calls", []) if call.get("function", {}).get("name") == "finish")
        finish_results = sum(1 for item in messages if item.get("role") == "tool" and item.get("message", {}).get("tool_call_id") == "s4-finish")
        passed = bool(approved.status_code == 200 and execution.status_code == 200 and blocked and paused.get("status") == "PAUSED" and resumed_response and resumed_response.status_code == 200 and final.get("status") == "COMPLETED" and finish_assistant_calls == 1 and finish_results == 1)
        second.logs.append(f"SCENARIO_RESULT: {'PASS' if passed else 'FAIL'}; restart_status={paused.get('status')}; resumed={bool(resumed_response and resumed_response.status_code == 200)}; final_status={final.get('status')}; finish_calls={finish_assistant_calls}; finish_results={finish_results}")
        return passed, first.logs + second.logs
    except Exception as exc:
        logs = first.logs + (second.logs if second else [])
        logs.append(f"SCENARIO_RESULT: FAIL; exception={type(exc).__name__}: {exc}")
        return False, logs
    finally:
        first.stop()
        if second:
            second.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("offline", "live"), required=True)
    parser.add_argument("--only", choices=("S1", "S2", "S3", "S4", "S4_AGENT_LOOP"), action="append")
    parser.add_argument("--summary-only", action="store_true", help="Print scenario evidence and results without request payload dumps")
    args = parser.parse_args()
    base = Path(tempfile.mkdtemp(prefix=f"mantis-parity-{args.mode}-"))
    scenarios = [("S1", scenario_1), ("S2", scenario_2), ("S3", scenario_3), ("S4", scenario_4), ("S4_AGENT_LOOP", scenario_4_agent_loop)]
    results: list[bool] = []
    previous_fallback_flag = os.environ.get("MANTIS_EVAL_DISABLE_MOCK_FALLBACK")
    previous_path = os.environ.get("PATH", "")
    # AgentCommandService intentionally inherits only a safe PATH.  Put this
    # evaluation process's venv first so the allowlisted ``python -m pytest``
    # command runs with the same interpreter used to launch the harness.
    venv_bin = str(Path(sys.executable).resolve().parent)
    os.environ["PATH"] = venv_bin + os.pathsep + previous_path
    if args.mode == "live":
        os.environ["MANTIS_EVAL_DISABLE_MOCK_FALLBACK"] = "1"
    try:
        print(f"Mantis parity run: mode={args.mode} temp={base}")
        selected = set(args.only or ())
        for label, function in scenarios:
            if selected and label not in selected:
                continue
            passed, logs = function(args.mode, base)
            results.append(passed)
            print(f"\n=== {label} {'PASS' if passed else 'FAIL'} ===")
            for line in logs:
                if not args.summary_only or any(marker in line for marker in ("SCENARIO_RESULT", "OFFLINE_MOCK_EDIT", "S1_VERIFY_EVIDENCE")):
                    print(line)
        print(f"\nSUMMARY {sum(results)}/{len(results)} passed")
        return 0 if all(results) else 1
    finally:
        if previous_fallback_flag is None:
            os.environ.pop("MANTIS_EVAL_DISABLE_MOCK_FALLBACK", None)
        else:
            os.environ["MANTIS_EVAL_DISABLE_MOCK_FALLBACK"] = previous_fallback_flag
        os.environ["PATH"] = previous_path
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
