"""Deterministic preservation scenarios for the conversation compactor."""
from __future__ import annotations

import json
from typing import Any

from backend.services.conversation_context import compact_conversation


def build_scenarios() -> list[dict[str, Any]]:
    labels = [
        ("original requirements", "Original requirement: keep public API stable."),
        ("follow-up correction", "Follow-up correction: retain the null-token guard."),
        ("project conventions", "Project convention must keep imports grouped and typed."),
        ("relevant source code", "def validate_access_token(token): return token.startswith('access-')"),
        ("file paths", "Changed path src/auth.py and tests/test_auth.py."),
        ("symbol references", "Decision: call validate_access_token from SessionGuard."),
        ("dependencies", "Required dependency: pydantic remains pinned at the project version."),
        ("previous changes", "Applied changes: token parsing moved to auth.py."),
        ("pending approvals", "Command approval required before test execution."),
        ("diagnostic messages", "ERROR: token signature mismatch at auth.py:42."),
        ("test failures", "FAILED tests/test_auth.py::test_invalid_signature."),
        ("verification evidence", "Verification: pytest reported 38 passed and 1 failed."),
        ("tool relationships", "read_file call and its matching tool result remain paired."),
        ("workspace boundaries", "Current workspace fixture marker WORKSPACE-CURRENT."),
        ("30-step limit", "Agent must stop at the configured 30-step limit."),
        ("cancellation", "Cancellation request must stop before the next provider call."),
        ("RunStore recovery", "RunStore checkpoint preserved staged changes for recovery."),
        ("selected code", "Selected code must remain higher priority than repository map."),
        ("line references", "Diagnostic line 142 in src/session.py identifies the call site."),
        ("error recovery", "Previous error was recovered after rereading current file contents."),
    ]
    cases = []
    for label, evidence in labels:
        for variant in (1, 2):
            marker = f"RETENTION-{label.upper().replace(' ', '-')}-{variant}"
            required = f"{evidence} {marker}"
            old_user = {"role": "user", "content": f"Original task detail: {required}"}
            assistant = {"role": "assistant", "content": f"Decision: preserve exactly this verified fact: {required}"}
            tool_id = f"old-{len(cases)}"
            tool_data = {"error": required, "path": "src/auth.py", "tests": required,
                         "verification": required, "stdout": "bulk output " * 900}
            old_group = [old_user, assistant,
                         {"role": "assistant", "content": "", "tool_calls": [{"id": tool_id, "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
                         {"role": "tool", "tool_call_id": tool_id, "content": json.dumps(tool_data)}]
            body = list(old_group)
            for n in range(3):
                body.append({"role": "user", "content": f"Intermediate requirement {n}: keep the task moving."})
                body.append({"role": "assistant", "content": f"Intermediate result {n}: noted."})
            latest = f"Latest instruction: keep this current constraint for {marker}."
            recent_id = f"recent-{len(cases)}"
            body.extend([
                {"role": "user", "content": latest},
                {"role": "assistant", "content": "", "tool_calls": [{"id": recent_id, "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": recent_id, "content": json.dumps({"path": "src/auth.py", "content": evidence})},
            ])
            cases.append({
                "scenario": f"{len(cases) + 1:02d} {label} variant {variant}",
                "messages": [{"role": "system", "content": "Keep system policy unchanged."}, *body],
                "required": [marker, latest, evidence],
                "foreign_workspace_marker": f"WORKSPACE-OTHER-SECRET-{marker}",
                "tool_call_id": recent_id,
            })
    return cases


def verify_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    compacted = compact_conversation(scenario["messages"], budget=1_500)
    serialized = json.dumps(compacted, ensure_ascii=False)
    missing = [item for item in scenario["required"] if item not in serialized]
    systems = [item for item in compacted if item.get("role") == "system"]
    calls = {call.get("id") for item in compacted for call in item.get("tool_calls", []) or []}
    results = {item.get("tool_call_id") for item in compacted if item.get("role") == "tool"}
    paired = calls == results and scenario["tool_call_id"] in calls
    return {
        "scenario": scenario["scenario"],
        "passed": not missing and len(systems) == 1 and scenario["foreign_workspace_marker"] not in serialized and paired,
        "required_content_retained": not missing,
        "missing_content": missing,
        "one_system_instruction": len(systems) == 1,
        "tool_call_result_pairs_complete": paired,
        "foreign_workspace_content_absent": scenario["foreign_workspace_marker"] not in serialized,
    }
