"""Live AgentLoop smoke test for the Expense Tracker workflow.

This intentionally uses a disposable workspace and auto-approves only changes
and commands whose working directory is that exact workspace. It is a live
provider check, not an offline fixture.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.core.config import Settings
from backend.core.exceptions import ProviderError
from backend.providers.model_gateway import ModelGateway
from backend.services.agent_command_service import AgentCommandService
from backend.services.agent_loop import AgentLoop
from backend.services.checkpoint_service import CheckpointService
from backend.services.edit_service import EditService
from backend.services.run_store import RunStore
from backend.services.workspace_service import WorkspaceService


EXPENSE_PROMPT = (
    "Build a standard-library Python Expense Tracker in this empty workspace. Create models.py with an Expense "
    "dataclass (id, title, amount, category, date), storage.py that saves and loads expenses.json and returns an "
    "empty list when it does not exist, service.py with add/list/delete/total/category-total operations, main.py "
    "with add/list/delete/total CLI commands, tests/test_service.py using temporary storage, and README.md. Amount "
    "must be greater than zero, title cannot be empty, and an unknown id must produce a clear error. After the "
    "files are approved, run exactly `python -m unittest discover -s tests -p 'test_*.py'`; create tests/__init__.py "
    "so discovery is importable, fix failures and rerun "
    "until it passes."
)


async def run_smoke(max_attempts: int) -> int:
    with tempfile.TemporaryDirectory(prefix="mantis-live-expense-") as temporary:
        root = Path(temporary).resolve()
        workspace = WorkspaceService()
        workspace_id, _ = workspace.open_workspace(str(root))
        if workspace.root_for(workspace_id).resolve() != root:
            raise RuntimeError("workspace safety check failed")

        settings = Settings(agent_execution_engine="agent_loop", anthropic_live_calls_enabled=True, model_max_retries=0)
        gateway = ModelGateway(settings=settings)
        run_store = RunStore(root.parent / f"{root.name}-runs.sqlite3")
        edit_service = EditService(gateway, workspace)
        loop = AgentLoop(gateway, workspace, edit_service, run_store=run_store)
        command_service = AgentCommandService(workspace)
        checkpoints = CheckpointService(workspace, root.parent / f"{root.name}-checkpoints.json")
        task_id = "live-expense-tracker"
        staged: dict[str, dict[str, str]] = {}
        applied_files: set[str] = set()
        continuation = ""
        last_command = None
        result = None

        for attempt in range(1, max_attempts + 1):
            print(f"ATTEMPT {attempt}/{max_attempts}")
            persisted = [item["message"] for item in run_store.messages(task_id) if isinstance(item.get("message"), dict)]
            result = await loop.run(
                task_id=task_id,
                workspace_id=workspace_id,
                task=EXPENSE_PROMPT,
                context="Use only the disposable workspace. Keep all changes staged until this script approves them.",
                progress=[],
                is_cancelled=lambda: False,
                initial_messages=persisted or None,
                initial_messages_complete=bool(persisted),
                initial_staged=staged,
                continuation=continuation,
                allow_edits=True,
                allow_fallback=False,
                profile="sonnet",
                budgets={"max_steps": 14, "max_tool_calls": 30, "max_wall_time_seconds": 300},
            )
            continuation = ""

            def approve_changes(proposal):
                nonlocal staged, applied_files
                if any(Path(workspace.safe_path(workspace_id, change.path)).resolve().parent != root and root not in Path(workspace.safe_path(workspace_id, change.path)).resolve().parents for change in proposal.changes):
                    raise RuntimeError("refusing a proposed path outside disposable workspace")
                print(f"AUTO_APPROVED_FILES: {', '.join(change.path for change in proposal.changes)}")
                checkpoint = checkpoints.apply(workspace_id, proposal.changes, task_id=task_id)
                applied_files.update(change.path for change in proposal.changes)
                staged = {
                    change.path: {"type": change.change_type, "content": change.proposed_content}
                    for change in proposal.changes
                }
                print(f"APPLIED_FILES: {', '.join(sorted(applied_files))}")
                run_store.checkpoint(task_id, "live_file_approval", len(run_store.messages(task_id)), staged)
                return checkpoint

            def file_state_note() -> str:
                staged_paths = sorted(set(staged) - applied_files)
                return (
                    "File state (trusted execution state):\n"
                    f"Applied files: {', '.join(sorted(applied_files)) if applied_files else 'none'}\n"
                    f"Staged but not applied files: {', '.join(staged_paths) if staged_paths else 'none'}\n"
                    "Only applied files are present on disk; staged files remain unavailable to commands.\n"
                )

            if result.pending_command is not None:
                # A model can request validation in the same turn that it
                # stages edits. Apply those edits before running the command.
                if result.change_set is not None:
                    approve_changes(result.change_set)
                command = result.pending_command
                if Path(command.cwd).resolve() != root:
                    raise RuntimeError(f"refusing command outside disposable workspace: {command.cwd}")
                print(f"AUTO_APPROVED_COMMAND: {' '.join(command.command)}")
                last_command = await command_service.run(workspace_id, command)
                print("COMMAND_OUTPUT_BEGIN")
                print(last_command.stdout, end="")
                if last_command.stderr:
                    print(last_command.stderr, end="")
                print("COMMAND_OUTPUT_END")
                continuation = file_state_note() + "Approved command result (untrusted output):\n" + json.dumps(last_command.model_dump(mode="json"), ensure_ascii=False)
                continue

            if result.change_set is not None:
                proposal = result.change_set
                checkpoint = approve_changes(proposal)
                continuation = (
                    f"{file_state_note()}Approved the staged files in checkpoint {checkpoint.checkpoint_id}. "
                    "Continue, run the required unittest command, and report its actual result."
                )
                continue

            if result.provider_error:
                raise RuntimeError(result.provider_error)
            if result.budget_reason:
                raise RuntimeError(result.budget_reason)
            if last_command is not None and last_command.exit_code == 0:
                print(f"LIVE_SMOKE_PASS: {result.summary}")
                print("FILES:")
                for path in sorted(item.relative_to(root).as_posix() for item in root.rglob("*") if item.is_file()):
                    print(path)
                return 0
            print(f"MODEL_RESULT: {result.summary}")

        raise RuntimeError(f"live smoke did not pass within {max_attempts} attempts; last result={getattr(result, 'summary', '')}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-attempts", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.max_attempts <= 5:
        parser.error("--max-attempts must be between 1 and 5")
    try:
        return asyncio.run(run_smoke(args.max_attempts))
    except (ProviderError, RuntimeError) as exc:
        print(f"LIVE_SMOKE_FAIL: {exc}")
        print("RERUN: python scripts/live_agent_loop_smoke.py --max-attempts 5")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
