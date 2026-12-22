"""Isolated long-running AgentLoop token benchmark for Phase 1.2C.2.

The existing Phase 1.2 20-workload suite remains unchanged. This suite reuses
its offline AgentLoop/MockProvider harness with a separate set of longer runs.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "290f0d38e614a0b0fe964c2ba3aef1dad54d10ff"

# (id, title, task, user context, tool rounds, prior turns, large tool history)
LONG_WORKLOADS = [
    ("01", "Five tool rounds", "Explain token validation in auth.py.", "", 5, 0, False),
    ("02", "Ten tool rounds", "Fix the single-file token validation behavior in auth.py.", "", 10, 0, False),
    ("03", "Twenty tool rounds", "Debug auth.py while preserving the regression evidence.", "", 20, 0, True),
    ("04", "Thirty permitted tool steps", "Complete the long-running auth task and preserve every requirement.", "", 29, 10, True),
    ("05", "Repeated file reads", "Read auth.py repeatedly and report the stable findings.", "", 10, 0, False),
    ("06", "Multiple changed files", "Review authentication changes across multiple files and tests.", "Changed paths: src/auth.py, src/session.py, tests/test_auth.py, src/token_store.py.", 12, 0, False),
    ("07", "Sequential debugging", "Debug the token failure sequentially using source and diagnostics.", "First failure: expired token accepted. Preserve the traceback and test name.", 15, 8, True),
    ("08", "Long conversation history", "Continue the original debugging task with the latest evidence.", "", 8, 18, True),
    ("09", "Repeated test failures", "Investigate repeated auth test failures and retain exact diagnostics.", "FAILED tests/test_auth.py::test_expired_token; exit code 1.", 12, 10, True),
    ("10", "Large repository exploration", "Explore repository authentication structure and relevant files.", "Bound repository exploration to evidence relevant to token validation.", 12, 0, False),
    ("11", "Follow-up instructions", "Apply the latest follow-up while preserving all earlier requirements.", "", 10, 12, True),
    ("12", "Mid-task requirement correction", "Fix token validation and retain the approval gate.", "", 12, 8, True),
]


def _worker(root: Path, destination: Path) -> None:
    os.environ["MANTIS_OFFLINE_MODE"] = "1"
    os.environ["MANTIS_BENCH_SUITE"] = "longrun"
    import importlib.util

    harness_path = ROOT / "scripts" / "benchmark_token_optimization_phase12.py"
    spec = importlib.util.spec_from_file_location("phase12_benchmark_harness", harness_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load the existing offline benchmark harness")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.WORKLOADS = LONG_WORKLOADS
    import asyncio
    asyncio.run(module.run_worker(root.resolve(), destination.resolve()))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-output", type=Path, help=argparse.SUPPRESS)
    regression_default = os.environ.get("MANTIS_PHASE12C1_REGRESSION_ROOT")
    parser.add_argument("--regression-root", type=Path, default=Path(regression_default) if regression_default else None)
    parser.add_argument("--phase12c1-commit", default="HEAD")
    parser.add_argument("--output", type=Path, help="Optional report path; defaults to the Phase 1.2C.2 report")
    args = parser.parse_args()
    if args.worker_root:
        if not args.worker_output:
            parser.error("--worker-output is required with --worker-root")
        _worker(args.worker_root, args.worker_output)
        return

    if args.regression_root is None or not args.regression_root.is_dir():
        parser.error("Pass --regression-root (or set MANTIS_PHASE12C1_REGRESSION_ROOT) to the preserved Phase 1.2C.1 source snapshot")
    with tempfile.TemporaryDirectory(prefix="mantis-phase12c2-longrun-") as temp_name:
        temp = Path(temp_name)
        archive = temp / "baseline.tar"
        with archive.open("wb") as stream:
            subprocess.run(["git", "archive", "--format=tar", BASELINE], cwd=ROOT, stdout=stream, check=True)
        baseline_root = temp / "baseline"
        baseline_root.mkdir()
        with tarfile.open(archive) as bundle:
            bundle.extractall(baseline_root, filter="data")
        c1_archive = temp / "phase12c1.tar"
        with c1_archive.open("wb") as stream:
            subprocess.run(["git", "archive", "--format=tar", args.phase12c1_commit], cwd=ROOT, stdout=stream, check=True)
        c1_root = temp / "phase12c1-corrected"
        c1_root.mkdir()
        with tarfile.open(c1_archive) as bundle:
            bundle.extractall(c1_root, filter="data")
        implementations = [
            ("original", baseline_root),
            ("pre_fix_regression", args.regression_root.resolve()),
            ("phase12c1_corrected", c1_root),
            ("phase12c2", ROOT),
        ]
        runs = {}
        for label, source_root in implementations:
            output = temp / f"{label}.json"
            subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--worker-root", str(source_root), "--worker-output", str(output)],
                cwd=ROOT,
                env={**os.environ, "MANTIS_OFFLINE_MODE": "1", "MANTIS_BENCH_SUITE": "longrun"},
                check=True,
            )
            runs[label] = json.loads(output.read_text(encoding="utf-8"))

        report_rows = []
        for index, current in enumerate(runs["phase12c2"]):
            original = runs["original"][index]
            regression = runs["pre_fix_regression"][index]
            c1 = runs["phase12c1_corrected"][index]
            corrected = current
            per_arm = {"original": original, "pre_fix_regression": regression,
                       "phase12c1_corrected": c1, "phase12c2": corrected}
            arm_summary = {}
            for label, row in per_arm.items():
                sizes = row["input_tokens_by_iteration"]
                observed_paths = {path for request in row["requests"] for path in request.get("source_paths", [])}
                required_paths = ["src/auth.py"]
                if row["id"] == "06":
                    required_paths = ["src/auth.py", "src/session.py", "tests/test_auth.py", "src/token_store.py"]
                metrics = row.get("optimization_metrics", {})
                arm_summary[label] = {
                    "estimated_input_tokens": row["estimated_input_before"],
                    "provider_requests": row["provider_requests"],
                    "retry_count": row["retry_count"],
                    "input_tokens_per_request": sizes,
                    "cumulative_input_by_iteration": _cumulative(sizes),
                    "compression_activation_count": metrics.get("conversation_compaction_activations", 0),
                    "compaction_attempt_count": metrics.get("conversation_compaction_attempts", 0),
                    "latency_ms": row["latency_ms"],
                    "peak_traced_memory_bytes": row["peak_traced_memory_bytes"],
                    "task_retained": row["context_retained"],
                    "required_source_paths_retained": all(path in observed_paths for path in required_paths),
                    "mid_task_correction_retained": row["mid_task_correction_injected"],
                    "tool_protocol_correct": row["tool_protocol_correct"],
                }
            report_rows.append({"id": current["id"], "workload": current["workload"], "implementations": arm_summary})

        totals = {name: sum(row["implementations"][name]["estimated_input_tokens"] for row in report_rows) for name in runs}
        c1_commit = subprocess.check_output(["git", "rev-parse", args.phase12c1_commit], cwd=ROOT, text=True).strip()
        report = {
            "mode": "offline MockProvider; complete serialized provider-bound attempts; estimated tokens, not Claude usage",
            "baseline_commit": BASELINE,
            "pre_fix_regression_source": str(args.regression_root.resolve()),
            "phase12c1_corrected_commit": c1_commit,
            "workloads": report_rows,
            "aggregate": {
                "estimated_input_tokens": totals,
                "savings_vs_phase12c1_corrected": totals["phase12c1_corrected"] - totals["phase12c2"],
                "savings_vs_phase12c1_corrected_percent": round(100 * (totals["phase12c1_corrected"] - totals["phase12c2"]) / max(1, totals["phase12c1_corrected"]), 2),
                "increase_vs_pre_fix_regression": totals["pre_fix_regression"] - totals["phase12c2"],
                "savings_vs_original": totals["original"] - totals["phase12c2"],
                "savings_vs_original_percent": round(100 * (totals["original"] - totals["phase12c2"]) / max(1, totals["original"]), 2),
                "all_corrected_context_retained": all(row["implementations"]["phase12c2"]["task_retained"] and row["implementations"]["phase12c2"]["required_source_paths_retained"] and row["implementations"]["phase12c2"]["mid_task_correction_retained"] for row in report_rows),
                "all_corrected_tool_protocols_valid": all(row["implementations"]["phase12c2"]["tool_protocol_correct"] for row in report_rows),
                "total_corrected_compaction_activations": sum(row["implementations"]["phase12c2"]["compression_activation_count"] for row in report_rows),
            },
        }
        destination = (args.output.resolve() if args.output else ROOT / "benchmarks" / "token_optimization_phase12c2_longrun_results.json")
        destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report["aggregate"], indent=2))
        print(f"Wrote {destination}")


def _cumulative(values: list[int]) -> list[int]:
    total = 0
    result = []
    for value in values:
        total += value
        result.append(total)
    return result


if __name__ == "__main__":
    main()
