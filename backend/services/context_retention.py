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


def build_long_history_scenarios() -> list[dict[str, Any]]:
    """Additional long-run cases with many complete rounds and distinct facts."""
    labels = [
        "approval gate", "latest correction", "original task", "diagnostic", "test evidence",
        "changed file", "source symbol", "dependency", "workspace scope", "verification result",
        "pending approval", "error recovery", "selected code", "file path", "line reference",
        "multiple files", "security rule", "tool relationship", "cancellation", "step limit",
    ]
    scenarios = []
    for index, label in enumerate(labels):
        marker = f"LONG-RETENTION-{index:02d}-{label.upper().replace(' ', '-')}"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": "System security instruction: never bypass approvals or workspace isolation."},
            {"role": "user", "content": f"Original task: preserve the {label}; marker {marker}."},
        ]
        required = [f"Original task: preserve the {label}; marker {marker}."]
        for round_number in range(12):
            call_id = f"long-{index}-{round_number}"
            diagnostic = f"ERROR {marker} round={round_number} path=src/auth.py line={40 + round_number}"
            messages.extend([
                {"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": f"src/round_{round_number}.py"})}}]},
                {"role": "tool", "tool_call_id": call_id, "content": json.dumps({
                    "path": f"src/round_{round_number}.py", "line": 40 + round_number,
                    "diagnostics": diagnostic, "approval": "pending" if label in {"approval gate", "pending approval"} else "none",
                    "verification": f"pytest evidence {marker}" if round_number == 4 else "",
                    "content": f"def inspect_{round_number}(): return '{marker}'\n" + ("bulk source evidence\n" * 250),
                })},
            ])
            if round_number < 11:
                followup = f"Follow-up {round_number}: retain the {label} requirement and check current evidence."
                messages.append({"role": "user", "content": followup})
                required.append(followup)
        latest = f"Latest instruction: preserve {label} marker {marker} and do not lose the final result."
        messages.append({"role": "user", "content": latest})
        required.append(latest)
        scenarios.append({
            "scenario": f"long history {index + 1:02d}: {label}",
            "messages": messages,
            "required": required + [f"ERROR {marker} round=0 path=src/auth.py line=40"],
            "tool_call_id": f"long-{index}-11",
            "system_instruction": "never bypass approvals or workspace isolation",
        })
    return scenarios


def verify_long_history_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    compacted = compact_conversation(scenario["messages"], budget=7_000)
    serialized = json.dumps(compacted, ensure_ascii=False)
    missing = [item for item in scenario["required"] if item not in serialized]
    systems = [item for item in compacted if item.get("role") == "system"]
    calls = {call.get("id") for item in compacted for call in item.get("tool_calls", []) or []}
    results = {item.get("tool_call_id") for item in compacted if item.get("role") == "tool"}
    paired = calls == results and scenario["tool_call_id"] in calls
    return {
        "scenario": scenario["scenario"],
        "passed": not missing and len(systems) == 1 and scenario["system_instruction"] in serialized and paired,
        "required_content_retained": not missing,
        "missing_content": missing,
        "system_instruction_retained": scenario["system_instruction"] in serialized,
        "tool_call_result_pairs_complete": paired,
        "original_size_tokens": len(json.dumps(scenario["messages"], ensure_ascii=False)) // 4,
        "compacted_size_tokens": len(json.dumps(compacted, ensure_ascii=False)) // 4,
    }
