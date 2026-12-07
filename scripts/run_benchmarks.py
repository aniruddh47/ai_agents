"""Run the Phase 1 model comparison matrix when explicitly authorized.

Without GROQ_API_KEY this script writes a pending report and performs no network calls.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from time import perf_counter

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.config import get_model_catalog, get_settings
from backend.providers.model_gateway import ModelGateway


CASES = {
    "general_question_answering": "What is the capital of France? Return one sentence.",
    "business_reasoning": "List two risks and two mitigations for a small software project.",
    "code_generation": "Write a Python function that returns the sum of two integers.",
    "mathematical_reasoning": "What is 17 * 19? Show the arithmetic briefly.",
    "structured_json_generation": "Return JSON with keys answer and confidence for the value 2+2.",
    "tool_calling": "Use the supplied tool to record that this is a benchmark.",
    "multi_step_task_planning": "Give a three-step plan for adding unit tests to a Python module.",
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "record_benchmark",
            "description": "Record a benchmark marker.",
            "parameters": {"type": "object", "properties": {"marker": {"type": "string"}}, "required": ["marker"]},
        },
    }
]


async def run(live: bool) -> dict:
    output = {
        "status": "pending_live_execution",
        "provider": "groq",
        "models": ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"],
        "cases": list(CASES),
        "results": [],
        "notes": "Live results are recorded only after actual execution.",
    }
    if not live or not os.getenv("GROQ_API_KEY"):
        output["notes"] = "GROQ_API_KEY unavailable or --live not supplied; no network calls made."
        return output

    gateway = ModelGateway(settings=get_settings(), catalog=get_model_catalog())
    profiles = {"qwen/qwen3.8-27b": "general", "openai/gpt-oss-20b": "reasoning"}
    for model_id, profile in profiles.items():
        for task_type, prompt in CASES.items():
            started = perf_counter()
            row = {"model": model_id, "task_type": task_type, "correctness": "not_automatically_scored"}
            try:
                response = await gateway.complete(
                    [{"role": "user", "content": prompt}],
                    profile=profile,
                    response_format={"type": "json_object"} if task_type == "structured_json_generation" else None,
                    tools=TOOLS if task_type == "tool_calling" else None,
                )
                row.update(
                    {
                        "response_time_ms": response.latency_ms,
                        "input_tokens": response.usage.prompt_tokens,
                        "output_tokens": response.usage.completion_tokens,
                        "structured_output_valid": response.structured_data is not None if task_type == "structured_json_generation" else None,
                        "tool_calling_success": bool(response.tool_calls) if task_type == "tool_calling" else None,
                        "error": None,
                    }
                )
            except Exception as exc:
                row.update({"response_time_ms": (perf_counter() - started) * 1000, "error": getattr(exc, "code", "benchmark_error")})
            output["results"].append(row)
    output["status"] = "executed"
    return output


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Permit live Groq requests when GROQ_API_KEY exists")
    args = parser.parse_args()
    output = asyncio.run(run(args.live))
    path = PROJECT_ROOT / "benchmarks" / "results.json"
    path.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {path} ({output['status']})")


if __name__ == "__main__":
    main()

