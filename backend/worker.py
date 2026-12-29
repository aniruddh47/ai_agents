"""One-shot worker process for a durable Mantis Agent run.

The API process only supervises this process and serves persisted state. A
worker exits when it reaches a user/provider/approval boundary; resuming the
run starts a fresh worker from the SQLite checkpoint.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from backend.agents.development.config import MAX_CONTEXT_CHARS
from backend.agents.development.schemas import AgentCommand, ChangeSet
from backend.core.config import get_model_catalog, get_settings
from backend.providers.model_gateway import ModelGateway
from backend.providers.mock_provider import MockProvider
from backend.services.agent_loop import AgentLoop
from backend.services.agent_task_store import AgentTaskStore
from backend.services.agent_command_service import AgentCommandService
from backend.services.checkpoint_service import CheckpointService
from backend.services.edit_service import EditService
from backend.services.git_service import GitService
from backend.services.run_store import RunStore
from backend.services.workspace_service import WorkspaceService
from backend.services.code_index_service import CodeIndexService
from backend.services.postgres_database import PostgresDatabase
from backend.services.postgres_services import PostgresCodeIndexService


def _save(store: RunStore, task_store: AgentTaskStore, state: dict) -> None:
    workspace_root = str(state.get("workspace_root") or state.get("workspace_path") or state.get("run_workspace_path") or "")
    task_store.save(
        str(state["task_id"]),
        workspace_root,
        str(state.get("status", "running")),
        RunStore._sanitize(state),
    )
    store.save_state(state, phase=str(state.get("phase", "")))


def _allow_model_fallback(state: dict) -> bool:
    """Use the persisted Auto-vs-explicit decision across worker restarts."""
    value = state.get("allow_model_fallback")
    if isinstance(value, bool):
        return value
    return str(state.get("model_profile", "")).strip().lower() == "auto"


def _gateway(settings):
    if os.environ.get("MANTIS_WORKER_PROVIDER") == "mock":
        script_path = os.environ.get("MANTIS_WORKER_MOCK_SCRIPT")
        scripted = []
        if script_path:
            with Path(script_path).open("r", encoding="utf-8") as stream:
                scripted = json.load(stream)
        return ModelGateway(MockProvider(scripted_responses=scripted), settings=settings, catalog=get_model_catalog())
    return ModelGateway(settings=settings, catalog=get_model_catalog())


async def run_worker(run_id: str) -> int:
    store = RunStore(os.environ.get("MANTIS_RUN_DB_PATH"))
    state = store.get_state(run_id)
    if not state:
        return 2

    settings = get_settings()
    settings.validate_database_requirement()
    roots = [item.strip() for item in (settings.mantis_workspace_roots or "").split(";") if item.strip()]
    run_path = str(state.get("run_workspace_path") or state.get("workspace_path") or "")
    if not run_path:
        return 2
    roots.append(str(Path(run_path).parent))
    workspace = WorkspaceService(roots or None)
    workspace_id, _ = workspace.open_workspace(run_path)
    state["run_workspace_id"] = workspace_id
    task_store = AgentTaskStore()
    gateway = _gateway(settings)
    checkpoint = CheckpointService(workspace)
    edit_service = EditService(gateway, workspace)
    git_service = GitService(workspace, checkpoint)
    postgres = PostgresDatabase(settings) if settings.database_backend == "postgresql" else None
    code_index = PostgresCodeIndexService(workspace, postgres) if postgres else CodeIndexService(
        workspace,
        state.get("code_index_db_path") or Path(str(store.db_path) + f".{run_id}.code-index.sqlite3"),
    )
    # Index refresh is useful context, but it must not delay worker startup or
    # approval-state publication when several isolated workers start together.
    # AgentLoop continues to use the same authoritative index service; the
    # refresh runs in a bounded background thread and is never an execution
    # permission boundary.
    async def refresh_index() -> None:
        try:
            await asyncio.to_thread(code_index.refresh, workspace_id)
        except Exception:
            pass

    index_refresh_task = asyncio.create_task(refresh_index())
    loop = AgentLoop(gateway, workspace, edit_service, git_service=git_service, run_store=store, code_index=code_index)
    progress = state.setdefault("progress", ["Worker started"])
    state["status"] = "running"
    _save(store, task_store, state)
    store.append_event(run_id, "worker_started", {"pid": os.getpid()})

    heartbeat_stop = asyncio.Event()

    async def heartbeat() -> None:
        while not heartbeat_stop.is_set():
            store.heartbeat(run_id, phase="running")
            try:
                await asyncio.wait_for(heartbeat_stop.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        continuation = str(state.get("continuation", ""))
        approved_command = state.pop("approved_command", None)
        if approved_command:
            command = AgentCommand.model_validate(approved_command)
            state["status"] = "running"
            _save(store, task_store, state)
            command_result = await AgentCommandService(workspace).run(workspace_id, command)
            state["command_result"] = command_result
            continuation = (
                f"Approved command: {command_result.command}\nExit code: {command_result.exit_code}\n"
                f"STDOUT:\n{command_result.stdout}\nSTDERR:\n{command_result.stderr}"
            )
            store.append_event(run_id, "command_finished", {"exit_code": command_result.exit_code})
        staged: dict[str, dict[str, str]] = store.latest_staged(run_id)
        raw_changes = state.get("change_set")
        if isinstance(raw_changes, ChangeSet):
            raw_changes = raw_changes.model_dump(mode="json")
        if isinstance(raw_changes, dict):
            for change in raw_changes.get("changes", []):
                if change.get("status") == "pending":
                    staged[change["path"]] = {"type": change["change_type"], "content": change["proposed_content"]}

        # The worker is actively executing the model request at this point.
        # Use waiting_for_provider only when the gateway returns a scheduled
        # retry with a concrete next_retry_at value; otherwise a transient
        # rate-limit/network failure must finish as a visible error instead
        # of leaving the UI stuck in a misleading waiting state.
        state["status"] = "running"
        _save(store, task_store, state)
        persisted_messages = [item["message"] for item in store.messages(run_id) if isinstance(item.get("message"), dict)]
        result = await loop.run(
            task_id=run_id,
            workspace_id=workspace_id,
            task=str(state.get("task", "")),
            context=(
                str(state.get("context", ""))
                + "\n\nTask intake (user-authored constraints):\n"
                + json.dumps(state.get("intake", {}), ensure_ascii=False)[:4_000]
                + "\n\nRepository brief (untrusted repository data):\n"
                + json.dumps(state.get("repo_brief", {}), ensure_ascii=False)[:6_000]
            )[:MAX_CONTEXT_CHARS],
            progress=progress,
            is_cancelled=lambda: store.status(run_id) == "cancelled",
            initial_staged=staged,
            continuation=continuation,
            initial_messages=persisted_messages or None,
            allow_edits=state.get("intent") != "question",
            initial_checklist=state.get("checklist", []),
            budgets=state.get("budgets"),
            profile=str(state.get("model_profile", "auto")),
            allowed_scope=state.get("intake", {}).get("allowed_scope") if isinstance(state.get("intake"), dict) else None,
            allow_fallback=_allow_model_fallback(state),
        )
        if result.provider_error and result.next_retry_at:
            state["status"] = "waiting_for_provider"
            state["error"] = result.provider_error
            state["next_retry_at"] = result.next_retry_at
            progress.append("Waiting for provider")
        elif result.budget_reason:
            state["status"] = "failed"
            state["error"] = result.budget_reason
            progress.append("Run stopped by budget")
        elif result.cancelled:
            state["status"] = "cancelled"
            progress.append("Cancelled")
        elif result.pending_question:
            state.update(status="awaiting_user", question=result.pending_question, options=result.pending_options or [])
            progress.append("Waiting for clarification")
        elif result.pending_command:
            state["status"] = "pending_command"
            state["pending_command"] = result.pending_command
            if result.change_set:
                state["change_set"] = result.change_set
            progress.append("Command approval required")
        elif result.change_set:
            state["status"] = "pending_approval"
            result.change_set.workspace_id = str(state.get("workspace_id", result.change_set.workspace_id))
            state["change_set"] = result.change_set
            progress.append("Waiting for approval")
        else:
            if state.get("intent") == "small_edit":
                command_result = state.get("command_result")
                exit_code = getattr(command_result, "exit_code", None)
                if isinstance(command_result, dict):
                    exit_code = command_result.get("exit_code")
                if command_result is not None and exit_code == 0:
                    command = list(getattr(command_result, "command", []) or (command_result.get("command", []) if isinstance(command_result, dict) else []))
                    state["status"] = "completed"
                    state["execution_status"] = "completed"
                    state["change_status"] = "not_applicable"
                    state["verification_status"] = "verified"
                    state["verification_evidence"] = [{
                        "command": command,
                        "exit_code": 0,
                        "stdout": str(getattr(command_result, "stdout", "") or (command_result.get("stdout", "") if isinstance(command_result, dict) else ""))[:4_000],
                        "stderr": str(getattr(command_result, "stderr", "") or (command_result.get("stderr", "") if isinstance(command_result, dict) else ""))[:4_000],
                        "duration_ms": getattr(command_result, "duration_ms", 0) or (command_result.get("duration_ms", 0) if isinstance(command_result, dict) else 0),
                        "source": "approved_command",
                    }]
                    state["error"] = None
                    progress.append("No file changes needed; verification passed")
                else:
                    state["status"] = "failed"
                    state["execution_status"] = "failed"
                    state["error"] = "Agent produced no file changes for this edit request."
                    progress.append("Failed (no file changes)")
            else:
                state["status"] = "completed"
                progress.append("Completed (no file changes)")
        state["plan"] = result.summary
        state["model_used"] = result.model_used
        if result.read_hashes:
            state["read_hashes"] = result.read_hashes
        state["checklist"] = result.checklist or state.get("checklist", [])
        state.pop("continuation", None)
        _save(store, task_store, state)
        store.append_event(run_id, "worker_finished", {"status": state["status"]})
        return 0
    except Exception as exc:
        state["status"] = "failed"
        state["error"] = f"{getattr(exc, 'code', 'agent_failed')}: {exc}"
        progress.append("Failed")
        _save(store, task_store, state)
        store.append_event(run_id, "worker_failed", {"error": state["error"]})
        return 1
    finally:
        heartbeat_stop.set()
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)
        if not index_refresh_task.done():
            index_refresh_task.cancel()
        await asyncio.gather(index_refresh_task, return_exceptions=True)


def main() -> None:
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        raise SystemExit("usage: python -m backend.worker <run_id>")
    raise SystemExit(asyncio.run(run_worker(sys.argv[1])))


if __name__ == "__main__":
    main()
