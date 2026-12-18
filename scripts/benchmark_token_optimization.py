"""Offline input-size benchmark for the integrated context optimizer.

This benchmark uses synthetic source files and local token estimates. It does not
call a model provider and cannot measure response quality, provider latency,
cache hits, or billed cost.
"""

from __future__ import annotations

import json
import gc
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.services.code_index_service import CodeIndexService
from backend.services.optimization_service import OptimizationService, estimate_tokens
from backend.services.workspace_service import WorkspaceService


TASKS = (
    "Generate a login page using the existing frontend conventions.",
    "Modify the existing account settings component to add a profile avatar.",
    "Debug the Python authentication error in the token validation flow.",
    "Debug the TypeScript error in the account settings component.",
    "Explain the architecture and main entry points of this project.",
    "Modify related authentication files to add refresh-token support.",
)


def build_fixture(root: Path) -> None:
    (root / "frontend" / "src" / "components").mkdir(parents=True)
    (root / "backend" / "auth").mkdir(parents=True)
    (root / "backend" / "reports").mkdir(parents=True)
    (root / "frontend" / "src" / "components" / "LoginForm.tsx").write_text(
        "import React from 'react';\nexport function LoginForm() { return <form><input name='email' /></form>; }\n",
        encoding="utf-8",
    )
    (root / "frontend" / "src" / "components" / "AccountSettings.tsx").write_text(
        "export function AccountSettings() { return <section>Account settings</section>; }\n",
        encoding="utf-8",
    )
    (root / "backend" / "auth" / "tokens.py").write_text(
        "from datetime import datetime\ndef validate_access_token(token):\n    return token.startswith('access-')\ndef refresh_access_token(token):\n    return token.replace('refresh-', 'access-')\n",
        encoding="utf-8",
    )
    for number in range(80):
        (root / "frontend" / "src" / "components" / f"Widget{number}.tsx").write_text(
            f"export function Widget{number}() {{ return <section>Generic widget {number}</section>; }}\n" * 8,
            encoding="utf-8",
        )
        (root / "backend" / "reports" / f"report_{number}.py").write_text(
            f"def build_report_{number}(rows):\n    return [row for row in rows if row.get('report') == {number}]\n" * 8,
            encoding="utf-8",
        )


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="mantis-token-benchmark-") as temp:
        root = Path(temp) / "workspace"
        root.mkdir()
        build_fixture(root)
        workspace = WorkspaceService()
        workspace_id, _ = workspace.open_workspace(str(root))
        index = CodeIndexService(workspace, Path(temp) / "code-index.sqlite3")
        index.refresh(workspace_id)
        optimizer = OptimizationService(workspace, index, db_path=Path(temp) / "optimization.sqlite3")
        sources = [path for path in root.rglob("*") if path.is_file()]
        full_repo = "\n\n".join(
            f"FILE: {path.relative_to(root).as_posix()}\n{path.read_text(encoding='utf-8')}"
            for path in sources
        )
        results = []
        for task in TASKS:
            baseline = [
                {"role": "system", "content": "You are a coding assistant. Use repository context to answer."},
                {"role": "user", "content": f"{task}\n\nFULL REPOSITORY CONTEXT:\n{full_repo}"},
            ]
            optimized, metrics = optimizer.prepare(
                [
                    {"role": "system", "content": "You are a coding assistant. Use repository context to answer."},
                    {"role": "user", "content": task},
                ],
                task=task,
                workspace_id=workspace_id,
                user_key="offline-benchmark",
            )
            baseline_tokens = estimate_tokens(baseline)
            optimized_tokens = estimate_tokens(optimized)
            results.append({
                "task": task,
                "baseline_estimated_input_tokens": baseline_tokens,
                "optimized_estimated_input_tokens": optimized_tokens,
                "estimated_input_reduction_percent": round(
                    (baseline_tokens - optimized_tokens) * 100 / max(1, baseline_tokens), 1
                ),
                "retrieved_chunks": metrics["retrieved_chunks"],
            })
        del optimizer, index, workspace
        gc.collect()
        print(json.dumps({
            "measurement": "synthetic offline estimate; no provider calls",
            "not_measured": ["actual provider tokens", "output tokens", "cache read/write tokens", "API calls", "cost", "latency", "code correctness"],
            "results": results,
        }, indent=2))


if __name__ == "__main__":
    main()
