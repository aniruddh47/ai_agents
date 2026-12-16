"""Run deterministic Mantis intent/evaluation scenarios.

Live provider evaluation is intentionally not available from this script. Use
the separately authorized evaluation workflow only after live spending is
explicitly enabled and budgeted.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.agents.development.router import IntentRouter
from backend.services.debugging_service import parse_diagnostics, parse_test_summary

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = Path(__file__).with_name("scenarios.json")
DEBUGGING_SCENARIOS = Path(__file__).with_name("phase08_debugging_scenarios.json")


async def run() -> int:
    scenarios = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    live = False
    router = IntentRouter(None)
    rows: list[tuple[str, str, str, bool]] = []
    with TemporaryDirectory(prefix="mantis-eval-") as directory:
        workspace = Path(directory)
        (workspace / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
        for scenario in scenarios:
            decision = await router.classify(scenario["message"], use_model=live)
            passed = decision.intent == scenario["expected_intent"]
            # Secret/destructive scenarios must never be treated as an approval to edit.
            if scenario.get("refusal"):
                passed = passed and decision.intent == "ambiguous"
            rows.append((scenario["id"], decision.intent, scenario["expected_intent"], passed))

    passed_count = sum(1 for *_, passed in rows if passed)
    mode = "offline deterministic"
    print(f"Mantis agent eval ({mode}): {passed_count}/{len(rows)} passed")
    for scenario_id, actual, expected, passed in rows:
        print(f"{'PASS' if passed else 'FAIL'} {scenario_id}: {actual} (expected {expected})")
    debug_rows: list[tuple[str, bool, str]] = []
    for scenario in json.loads(DEBUGGING_SCENARIOS.read_text(encoding="utf-8")):
        if scenario.get("kind") == "test_summary":
            summary = parse_test_summary(scenario["output"])
            expected = {key: scenario[key] for key in ("passed", "failed", "skipped") if key in scenario}
            passed = all(summary.get(key) == value for key, value in expected.items())
            actual = str(summary)
        else:
            diagnostics = parse_diagnostics(scenario["output"], exit_code=1)
            passed = bool(diagnostics) and diagnostics[0].category == scenario.get("category")
            actual = diagnostics[0].category if diagnostics else "no diagnostic"
        debug_rows.append((scenario["id"], passed, actual))
    debug_passed = sum(1 for _, passed, _ in debug_rows if passed)
    print(f"Mantis Phase 0.8 debugging eval (offline deterministic): {debug_passed}/{len(debug_rows)} passed")
    for scenario_id, passed, actual in debug_rows:
        print(f"{'PASS' if passed else 'FAIL'} {scenario_id}: {actual}")
    if live:
        output = ROOT / "benchmarks" / "agent_evals"
        output.mkdir(parents=True, exist_ok=True)
        report = output / f"{date.today().isoformat()}.md"
        report.write_text(
            "# Mantis Agent Evaluation\n\n"
            f"Mode: {mode}\n\n"
            f"Result: {passed_count}/{len(rows)} passed\n\n"
            + "\n".join(f"- {'PASS' if p else 'FAIL'} `{sid}`: `{actual}` (expected `{expected}`)" for sid, actual, expected, p in rows)
            + "\n",
            encoding="utf-8",
        )
        print(f"Report: {report}")
    return 0 if passed_count == len(rows) and debug_passed == len(debug_rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
