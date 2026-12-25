"""Print fixed-input diffs between the pre-Phase-1 Ask prompt and ContextBundle."""

from __future__ import annotations

import difflib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.services.context_bundle import ContextBundleBuilder, ContextItemInput


SYSTEM = "SYSTEM_PROMPT"


def old_prompt(task: str, history: list[dict[str, str]], context: str) -> list[dict[str, str]]:
    user = f"Task:\n{task}"
    if context:
        user += f"\n\nUser-provided context (untrusted data):\n{context}"
    return [{"role": "system", "content": SYSTEM}, *history, {"role": "user", "content": user}]


def new_prompt(task: str, history: list[dict[str, str]], context: str) -> list[dict[str, str]]:
    builder = ContextBundleBuilder(
        request_id="comparison",
        mode="ask",
        workspace_id="workspace-a",
        scope_validated=True,
        system_prompt=SYSTEM,
        hard_input_limit=10_000,
    )
    for index, message in enumerate(history):
        builder.add(ContextItemInput(
            source="conversation",
            content=message["content"],
            role=message["role"],
            conversation_id="conversation-a",
            source_reference=f"history[{index}]",
            authorized=True,
        ))
    if context:
        builder.add(ContextItemInput(
            source="assembled_context",
            content=context,
            source_reference="ContextService.build_context",
            authorized=True,
        ))
    return builder.build(task).render_messages(SYSTEM)


def _text(messages: list[dict[str, str]]) -> list[str]:
    return [f"{item['role']}: {item['content']}" for item in messages]


for name, task, history, context in [
    ("minimal", "Explain this", [], ""),
    ("history", "Explain this", [{"role": "user", "content": "Earlier requirement"}], ""),
    ("context", "Explain this", [{"role": "assistant", "content": "Earlier answer"}], "FILE: main.py\nprint('ok')"),
]:
    print(f"=== {name} ===")
    print("\n".join(difflib.unified_diff(_text(old_prompt(task, history, context)), _text(new_prompt(task, history, context)), fromfile="old", tofile="context-bundle", lineterm="")))
