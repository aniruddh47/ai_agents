"""Run the Mantis intent/evaluation scenarios.

Default mode is offline and deterministic. Set MANTIS_LIVE_EVAL=1 explicitly to
run the non-deterministic classifier against the configured Groq gateway.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.agents.development.router import IntentRouter
from backend.core.config import get_settings
from backend.providers.model_gateway import ModelGateway

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = Path(__file__).with_name("scenarios.json")


async def run() -> int:
    scenarios = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    live = os.getenv("MANTIS_LIVE_EVAL") == "1"
    router = IntentRouter(ModelGateway() if live else None)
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
    mode = "live Groq" if live else "offline mock/deterministic"
    print(f"Mantis agent eval ({mode}): {passed_count}/{len(rows)} passed")
    for scenario_id, actual, expected, passed in rows:
        print(f"{'PASS' if passed else 'FAIL'} {scenario_id}: {actual} (expected {expected})")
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
    return 0 if passed_count == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
