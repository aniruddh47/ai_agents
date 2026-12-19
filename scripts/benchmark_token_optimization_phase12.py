"""Offline, cumulative provider-input comparison against the Phase 1 baseline.

The baseline is extracted with read-only ``git archive`` into a temporary
directory. Neither repository checkout is modified. All provider responses are
scripted MockProvider data; no API credentials or network provider are used.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tracemalloc
import statistics
from pathlib import Path
from time import perf_counter
from typing import Any

BASELINE = "290f0d38e614a0b0fe964c2ba3aef1dad54d10ff"
ROOT = Path(__file__).resolve().parents[1]

WORKLOADS = [
    ("01", "Simple greeting", "Say hello in one short sentence.", "", 0, 0, False),
    ("02", "Basic coding question", "Explain a Python list comprehension with a small example.", "", 1, 0, False),
    ("03", "Project architecture explanation", "Explain the app architecture and entry points.", "Repository map: backend/main.py, backend/api, backend/services.", 2, 0, False),
    ("04", "Dependency analysis", "Identify relevant dependencies for the auth module.", "Relevant dependencies: fastapi, pydantic, httpx.", 1, 0, False),
    ("05", "Login page generation", "Add a login form consistent with the UI conventions.", "UI convention: React function components, accessible labels, existing CSS tokens.", 2, 0, False),
    ("06", "Single-file modification", "Update token validation in auth.py.", "FILE: src/auth.py\ndef validate_token(token): return False", 2, 0, False),
    ("07", "Multi-file modification", "Update authentication and its unit tests.", "Files: src/auth.py and tests/test_auth.py. Preserve public API.", 3, 0, False),
    ("08", "Large repository analysis", "Find where authentication is configured.", "Repository map with 45 relevant source paths; no full repository dump.", 3, 0, False),
    ("09", "Python debugging", "Debug the failing token validation test.", "Failure: expected valid token to pass; actual result False. Python 3.12.", 3, 0, False),
    ("10", "TypeScript debugging", "Find why the login form does not submit.", "TypeScript error: property onSubmit missing from LoginFormProps.", 2, 0, False),
    ("11", "Long conversation", "Continue the debugging conversation and fix the root cause.", "", 3, 10, False),
    ("12", "Repeated follow-up questions", "Apply the latest correction and retain the earlier constraints.", "", 3, 8, False),
    ("13", "Duplicate file reads", "Read auth.py twice, compare it, then finish.", "", 2, 0, False),
    ("14", "Large terminal output", "Diagnose the terminal failure and preserve error lines.", "Terminal output: 640 lines; pytest failed in test_token_validation with AssertionError.", 3, 0, False),
    ("15", "Git diff analysis", "Explain the relevant auth changes in the current diff.", "Diff summary: src/auth.py changed; tests/test_auth.py added; one failing assertion.", 2, 0, False),
    ("16", "Test failure investigation", "Identify the cause and verification evidence for this test failure.", "pytest: 1 failed, 38 passed. Failure at tests/test_auth.py:41. Exit code 1.", 3, 0, True),
    ("17", "Code refactoring", "Refactor token parsing while preserving behavior and callers.", "Convention: keep function signature stable; no new dependencies.", 3, 0, False),
    ("18", "Relevant symbol retrieval", "Locate validate_access_token and its call sites.", "Symbol: validate_access_token in src/auth.py; caller in src/session.py.", 2, 0, False),
    ("19", "Large tool-result history", "Summarize the important findings and retain diagnostics.", "", 4, 0, True),
    ("20", "Long-running agent transcript replay", "Finish the task using the original task and latest instruction.", "", 4, 18, True),
]


def make_history(turns: int, *, large_outputs: bool) -> list[dict[str, Any]]:
    history: list[dict[str, Any]] = []
    for number in range(turns):
        user_text = f"Follow-up {number}: preserve existing behavior and report verification."
        call_id = f"history-{number}"
        body = (f"historical diagnostic line {number}; warning: preserve this evidence.\n" * 60) if large_outputs else f"Earlier result for round {number}; source path src/auth.py."
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": "", "tool_calls":[{"id": call_id, "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "src/auth.py"})}}]},
            {"role": "tool", "tool_call_id": call_id, "content": json.dumps({"path": "src/auth.py", "content": body})},
            {"role": "assistant", "content": f"Verified round {number}; no approval was applied."},
        ])
    return history


def protocol_valid(messages: list[dict[str, Any]]) -> bool:
    pending: set[str] = set()
    for message in messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls", []) or []:
                call_id = str(call.get("id", ""))
                if not call_id or call_id in pending:
                    return False
                pending.add(call_id)
        elif message.get("role") == "tool":
            call_id = str(message.get("tool_call_id", ""))
            if call_id not in pending:
                return False
            pending.remove(call_id)
    return not pending


_COMPONENTS = (
    "system_instructions", "user_prompt", "project_memory", "workspace_rules",
    "active_file", "selected_code", "repository_map", "indexed_snippets",
    "relevant_source_code", "conversation_history", "conversation_summaries",
    "tool_arguments", "tool_results", "diagnostic_output", "tool_definitions",
    "other_serialized_overhead",
)


def attribute_request(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> tuple[int, dict[str, int]]:
    """Partition exactly the messages/tools payload counted by the token estimator.

    Categories are mutually exclusive. Raw provider request text is never
    written; the result contains counts only.
    """
    payload = {"messages": messages, "tools": tools or []}
    total_chars = len(json.dumps(payload, ensure_ascii=False, default=str))
    chars = {name: 0 for name in _COMPONENTS}
    call_names: dict[str, str] = {}

    def category_for_context(text: str) -> str:
        lowered = text.casefold()
        if "mantis project rules" in lowered:
            return "workspace_rules"
        if "mantis memory" in lowered:
            return "project_memory"
        if "repository map" in lowered:
            return "repository_map"
        if "indexed code" in lowered:
            return "indexed_snippets"
        if "selection:" in lowered or "selected code" in lowered:
            return "selected_code"
        if "file:" in lowered or "active file" in lowered:
            return "active_file"
        if any(marker in lowered for marker in ("traceback", "pytest", "diagnostic", "exit code", "stderr", "failed")):
            return "diagnostic_output"
        return "user_prompt"

    for index, message in enumerate(messages):
        serialized_message = len(json.dumps(message, ensure_ascii=False, default=str))
        content = message.get("content")
        serialized_content = len(json.dumps(content, ensure_ascii=False, default=str)) if content is not None else 0
        chars["other_serialized_overhead"] += max(0, serialized_message - serialized_content)
        role = message.get("role")
        if role == "system":
            category = "system_instructions"
        elif role == "tool":
            name = call_names.get(str(message.get("tool_call_id", "")), "")
            category = {
                "read_file": "relevant_source_code",
                "search_code": "indexed_snippets",
                "search_symbols": "indexed_snippets",
                "list_files": "repository_map",
                "run_command": "diagnostic_output",
            }.get(name, "tool_results")
        elif role == "assistant" and message.get("tool_calls"):
            category = "tool_arguments"
            for call in message.get("tool_calls") or []:
                call_names[str(call.get("id", ""))] = str((call.get("function") or {}).get("name", ""))
        elif role == "user" and isinstance(content, str) and content.startswith("Task:\n"):
            category = "user_prompt"
            task_marker = "\n\nUser-provided context (untrusted data):\n"
            if task_marker in content:
                prompt, context = content.split(task_marker, 1)
                prompt_chars = len(json.dumps(prompt, ensure_ascii=False))
                chars["user_prompt"] += prompt_chars
                chars[category_for_context(context)] += serialized_content - prompt_chars
                continue
            category = category_for_context(content)
        else:
            category = "conversation_history"
            if isinstance(content, str) and (
                "earlier conversation facts" in content.casefold()
                or "earlier completed tool rounds" in content.casefold()
            ):
                category = "conversation_summaries"
        chars[category] += serialized_content

    chars["tool_definitions"] += len(json.dumps(tools or [], ensure_ascii=False, default=str))
    accounted = sum(chars.values())
    chars["other_serialized_overhead"] += total_chars - accounted
    total_tokens = max(1, (total_chars + 3) // 4)
    tokens = {name: count // 4 for name, count in chars.items()}
    tokens["other_serialized_overhead"] += total_tokens - sum(tokens.values())
    assert sum(tokens.values()) == total_tokens
    return total_tokens, tokens


async def run_worker(repo_root: Path, destination: Path) -> None:
    repo_root = repo_root.resolve()
    sys.path.insert(0, str(repo_root))
    import backend
    imported_root_isolated = Path(backend.__file__).resolve().parent == (repo_root / "backend").resolve()
    if not imported_root_isolated:
        raise RuntimeError(f"Benchmark source contamination: imported backend from {backend.__file__}, expected {repo_root / 'backend'}")
    from backend.core.config import Settings, get_model_catalog
    from backend.core.exceptions import ProviderError
    from backend.providers.mock_provider import MockProvider
    from backend.core.schemas import ProviderResponse, TokenUsage
    from backend.providers.model_gateway import ModelGateway
    from backend.services.agent_loop import AgentLoop
    from backend.services.code_index_service import CodeIndexService
    from backend.services.context_service import ContextService
    from backend.services.edit_service import EditService
    from backend.services.spending_manager import SpendingManager
    from backend.services.workspace_service import WorkspaceService
    try:
        from backend.services.optimization_metrics import OptimizationMetrics
    except ImportError:  # phase baseline predates runtime optimization metrics
        OptimizationMetrics = None
    component_mode = os.environ.get("MANTIS_BENCH_COMPONENT_MODE", "combined")
    fast_ablation = os.environ.get("MANTIS_BENCH_FAST", "0") == "1"
    longrun_suite = os.environ.get("MANTIS_BENCH_SUITE") == "longrun"
    if component_mode not in {"combined", "quality_matched"}:
        import backend.providers.model_gateway as gateway_module
        import backend.services.agent_loop as agent_loop_module
        if component_mode not in {"conversation_compaction", "adaptive_gateway_budget"}:
            gateway_module.compact_conversation = lambda messages, **kwargs: messages
        if component_mode != "tool_output_compression":
            def baseline_tool_output(name, result, **kwargs):
                # Reproduce the original AgentLoop's serialized-result cap for
                # ablation only; production remains on structured compression.
                return json.dumps(result, ensure_ascii=False)[:agent_loop_module.MAX_TOOL_CHARS], {"duplicate_tokens": 0, "truncated_tokens": 0}
            agent_loop_module.compact_tool_output = baseline_tool_output
    if component_mode == "context_deduplication_off":
        import backend.services.context_service as context_service_module
        counter = iter(range(10_000_000))
        context_service_module.ContextService._content_hash = staticmethod(lambda content: f"ablation-{next(counter)}")

    results = []
    for number, title, task, context, tool_rounds, history_turns, large in WORKLOADS:
        with tempfile.TemporaryDirectory(prefix=f"mantis-phase12-{number}-") as temp:
            fixture = Path(temp) / "workspace"
            (fixture / "src").mkdir(parents=True)
            # Representative medium source file, not a whole repository baseline.
            source = "\n".join(
                [f"def helper_{i}(token): return token is not None" for i in range(720)]
                + ["", "def validate_access_token(token):", "    if not token:", "        raise ValueError('missing token')", "    return token.startswith('access-')"]
            )
            (fixture / "src" / "auth.py").write_text(source, encoding="utf-8")
            fixture_files = {"src/auth.py": source}
            if longrun_suite:
                fixture_files.update({
                    "src/session.py": "def require_token(token):\n    if not token: raise ValueError('missing session token')\n    return token\n" + "# session evidence\n" * 300,
                    "tests/test_auth.py": "def test_expired_token():\n    assert expires_at < now\n# FAILED evidence: expected expired token rejection\n" + "# test diagnostic\n" * 300,
                    "src/token_store.py": "def load_access_token(store):\n    return store.get('access_token')\n" + "# repository evidence\n" * 300,
                })
                fixture_files.update({
                    f"src/module_{index}.py": f"def inspect_module_{index}(token):\n    return token\n# distinct module evidence {index}\n" + "# module context\n" * 120
                    for index in range(30)
                })
                for relative, content in fixture_files.items():
                    target = fixture / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
            fixture_hash = hashlib.sha256(json.dumps(fixture_files, sort_keys=True).encode("utf-8")).hexdigest()
            workspace = WorkspaceService()
            workspace_id, _ = workspace.open_workspace(str(fixture))
            catalog = get_model_catalog()
            provider_responses: list[dict[str, Any] | Exception] = []
            if number == "16" or (longrun_suite and number == "09"):
                provider_responses.append(ProviderError("temporary mock network failure", code="network_unavailable", category="network"))
            long_paths = ["src/auth.py", "src/session.py", "tests/test_auth.py", "src/token_store.py", *(f"src/module_{index}.py" for index in range(30))]
            for i in range(tool_rounds):
                path = long_paths[i % len(long_paths)] if longrun_suite else "src/auth.py"
                provider_responses.append({"tool_calls": [{"id": f"read-{number}-{i}", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": path})}}]})
            provider_responses.append({"tool_calls": [{"id": f"finish-{number}", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"summary": f"Finished {title}; preserved requirements and verified available evidence."})}}]})
            script_fingerprint = hashlib.sha256(json.dumps([
                {"type": "error", "code": item.code, "category": item.category, "message": str(item)} if isinstance(item, Exception) else item
                for item in provider_responses
            ], sort_keys=True, default=str).encode("utf-8")).hexdigest()
            # Keep the SQLite database outside the per-workload directory. The
            # index service may retain open handles on Windows until the worker
            # exits, while fixture workspace files can still be cleaned here.
            index = CodeIndexService(workspace, destination.with_suffix(".index.sqlite3"))
            index.refresh(workspace_id)
            context_service = ContextService(workspace, index)
            retrieval_started = perf_counter()
            if component_mode in {"combined", "ranked_retrieval"}:
                retrieved_context, retrieved_files = context_service.build_context(workspace_id, query=task)
            elif component_mode in {"context_deduplication", "context_deduplication_off"}:
                duplicate_content = "def selected_auth(token):\n    return token is not None\n"
                (fixture / "src" / "selected.py").write_text(duplicate_content, encoding="utf-8")
                (fixture / "src" / "copy.py").write_text(duplicate_content, encoding="utf-8")
                workspace_id, _ = workspace.open_workspace(str(fixture))
                index.refresh(workspace_id)
                retrieved_context, retrieved_files = context_service.build_context(
                    workspace_id, current_file="src/selected.py", context_refs=["@file:src/copy.py"]
                )
            else:
                retrieved_context, retrieved_files = "", []
            retrieval_latency_ms = (perf_counter() - retrieval_started) * 1000
            quality_evidence = ""
            if component_mode == "quality_matched" and number in {"06", "07", "08", "09", "13", "16", "17", "18", "20"}:
                source_lines = source.splitlines()
                symbol_line = next(index for index, line in enumerate(source_lines) if "def validate_access_token" in line)
                start, end = max(0, symbol_line - 2), min(len(source_lines), symbol_line + 5)
                numbered = "\n".join(f"{index + 1}| {source_lines[index]}" for index in range(start, end))
                quality_evidence = f"RELEVANT SOURCE EVIDENCE: src/auth.py:{start + 1}-{end}\n{numbered}"
            scenario_context = "\n\n".join(part for part in (context, retrieved_context, quality_evidence) if part)
            snippets = [part for part in retrieved_context.split("INDEXED CODE: ")[1:]]
            query_terms = {term.casefold() for term in re.findall(r"[A-Za-z0-9_]+", task) if len(term) >= 3}
            relevant_snippets = sum(bool(query_terms.intersection(set(re.findall(r"[A-Za-z0-9_]+", item.casefold())))) for item in snippets)
            history = make_history(history_turns, large_outputs=large)
            history_fingerprint = hashlib.sha256(json.dumps(history, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

            class CapturingMockProvider(MockProvider):
                def __init__(self, capture_requests: bool):
                    super().__init__(scripted_responses=copy.deepcopy(provider_responses))
                    self.bound_requests = []
                    self.capture_requests = capture_requests
                async def complete(self, request):
                    # Snapshot exactly at the mocked provider boundary.
                    if self.capture_requests:
                        self.bound_requests.append(request.model_copy(deep=True))
                    self._script_index += 1
                    scripted = self.scripted_responses[self._script_index - 1]
                    if isinstance(scripted, Exception):
                        raise scripted
                    return ProviderResponse(
                        content=str(scripted.get("content", "")), model=request.model_id,
                        tool_calls=list(scripted.get("tool_calls", [])),
                        usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                    )

            async def execute(*, measure_memory: bool, capture_requests: bool = False):
                provider = CapturingMockProvider(capture_requests)
                gateway = ModelGateway(provider, settings=Settings(model_provider="groq", model_max_retries=1), catalog=catalog)
                optimization_metrics = None
                if OptimizationMetrics is not None:
                    optimization_metrics = OptimizationMetrics()
                    gateway.optimization_metrics = optimization_metrics
                loop = AgentLoop(gateway, workspace, EditService(gateway, workspace), code_index=index)
                injected_correction = False
                gateway_call_count = 0
                original_complete = gateway.complete
                async def complete_with_mid_task_correction(messages, *args, **kwargs):
                    nonlocal injected_correction, gateway_call_count
                    if longrun_suite and number == "12" and not injected_correction and gateway_call_count >= max(1, tool_rounds // 2):
                        messages.append({"role": "user", "content": "Mid-task correction: keep the existing approval gate and add the regression test before finishing."})
                        injected_correction = True
                    gateway_call_count += 1
                    return await original_complete(messages, *args, **kwargs)
                if longrun_suite and number == "12":
                    gateway.complete = complete_with_mid_task_correction
                if measure_memory:
                    tracemalloc.start()
                started = perf_counter()
                result = await loop.run(
                    task_id=f"benchmark-{number}", workspace_id=workspace_id, task=task,
                    context=scenario_context, progress=[], is_cancelled=lambda: False,
                    initial_messages=history, allow_edits=True, profile="coding",
                )
                elapsed = (perf_counter() - started) * 1000
                peak = 0
                if measure_memory:
                    _, peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
                metric_snapshot = optimization_metrics.snapshot(workspace_id=workspace_id, session_id=f"benchmark-{number}") if optimization_metrics is not None else {}
                return provider, result, elapsed, peak, metric_snapshot

            if fast_ablation:
                provider, result, elapsed_ms, peak_memory, metric_snapshot = await execute(measure_memory=False, capture_requests=True)
            else:
                _, _, _, peak_memory, _ = await execute(measure_memory=True, capture_requests=False)
                timed_runs = [await execute(measure_memory=False, capture_requests=False) for _ in range(2)]
                elapsed_ms = statistics.median(item[2] for item in timed_runs)
                provider, result, _, _, metric_snapshot = await execute(measure_memory=False, capture_requests=True)
            bound_requests = provider.bound_requests
            request_details = []
            provider_bound_content = []
            for request in bound_requests:
                messages = request.messages
                provider_bound_content.extend(str(message.get("content", "")) for message in messages)
                payload = {"messages": messages, "tools": request.tools or []}
                canonical = json.dumps(payload, ensure_ascii=False, default=str)
                request_tokens, components = attribute_request(messages, request.tools)
                by_role = {role: [item for item in messages if item.get("role") == role]
                           for role in ("system", "user", "assistant", "tool")}
                request_details.append({
                    "tokens": request_tokens,
                    "components": components,
                    "message_count": len(messages),
                    "role_counts": {role: len(items) for role, items in by_role.items()},
                    "role_tokens": {role: SpendingManager.estimate_input_tokens(items, []) for role, items in by_role.items() if items},
                    "tool_definition_tokens": SpendingManager.estimate_input_tokens([], request.tools),
                    "payload_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
                    "system_chars": sum(len(str(item.get("content") or "")) for item in by_role["system"]),
                    "tool_call_count": sum(len(item.get("tool_calls") or []) for item in by_role["assistant"]),
                    "user_content_sha256": hashlib.sha256("\n".join(str(item.get("content", "")) for item in by_role["user"]).encode("utf-8")).hexdigest(),
                    "source_paths": sorted({match for content in (str(item.get("content", "")) for item in messages) for match in re.findall(r"(?:src|tests)/[A-Za-z0-9_./-]+", content)}),
                    "user_instruction_count": len(by_role["user"]),
                })
            serialized_tokens = sum(item["tokens"] for item in request_details)
            content = "\n".join(provider_bound_content)
            task_retained = task in content
            complete_protocol = all(protocol_valid(call.messages) for call in bound_requests)
            retry_count = max(0, len(bound_requests) - result.model_calls)
            expected_evidence_retained = (not quality_evidence) or all(
                any(quality_evidence in str(message.get("content", "")) for message in request.messages
                    if message.get("role") == "user" and str(message.get("content", "")).startswith("Task:"))
                for request in bound_requests
            ) if bound_requests else not quality_evidence
            row = {
                "id": number, "workload": title, "estimated_input_before": serialized_tokens,
                "estimated_input_after": serialized_tokens, "estimated_tokens_saved": 0,
                "reduction_percent": 0.0, "provider_requests": len(bound_requests),
                "retry_count": retry_count, "latency_ms": round(elapsed_ms, 3),
                "peak_traced_memory_bytes": peak_memory, "context_retained": bool(task_retained),
                "tool_protocol_correct": bool(complete_protocol), "model_calls": result.model_calls,
                "tool_calls": result.tool_calls, "requests": request_details,
                "equivalence": {
                    "workspace_sha256": fixture_hash, "task_sha256": hashlib.sha256(task.encode("utf-8")).hexdigest(),
                    "history_sha256": history_fingerprint, "script_sha256": script_fingerprint,
                    "profile": "coding", "index_ready": index.status(workspace_id).get("status") == "ready",
                    "provider_cache": "mock_no_prompt_cache", "backend_import_isolated": imported_root_isolated,
                    "quality_evidence_retained": expected_evidence_retained,
                },
                "context_retrieval": {
                    "files": len(retrieved_files), "snippets": len(snippets),
                    "relevant_snippets": relevant_snippets,
                    "irrelevant_snippets": max(0, len(snippets) - relevant_snippets),
                    "context_chars": len(retrieved_context),
                    "latency_ms": round(retrieval_latency_ms, 3),
                },
            }
            if longrun_suite:
                row["optimization_metrics"] = metric_snapshot
                row["input_tokens_by_iteration"] = [item["tokens"] for item in request_details]
                all_user_text = "\n".join(
                    str(message.get("content", ""))
                    for request in bound_requests for message in request.messages
                    if message.get("role") == "user"
                )
                row["mid_task_correction_injected"] = number != "12" or "Mid-task correction" in all_user_text
            results.append(row)
    destination.write_text(json.dumps(results, indent=2), encoding="utf-8")


def compare_rows(baseline: list[dict[str, Any]], optimized: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    for old, new in zip(baseline, optimized, strict=True):
        before, after = old["estimated_input_before"], new["estimated_input_after"]
        saved = before - after
        rows.append({**new, "estimated_input_before": before, "estimated_input_after": after,
                     "estimated_tokens_saved": saved, "reduction_percent": round(100 * saved / max(1, before), 2),
                     "baseline_provider_requests": old["provider_requests"],
                     "optimized_provider_requests": new["provider_requests"],
                     "baseline_latency_ms": old["latency_ms"], "optimized_latency_ms": new["latency_ms"],
                     "baseline_peak_traced_memory_bytes": old["peak_traced_memory_bytes"],
                     "optimized_peak_traced_memory_bytes": new["peak_traced_memory_bytes"],
                     "baseline_context_retained": old["context_retained"],
                     "optimized_context_retained": new["context_retained"],
                     "baseline_tool_protocol_correct": old["tool_protocol_correct"],
                     "optimized_tool_protocol_correct": new["tool_protocol_correct"],
                     "baseline_request_details": old.get("requests", []),
                     "optimized_request_details": new.get("requests", [])})
    before = sum(row["estimated_input_before"] for row in rows)
    after = sum(row["estimated_input_after"] for row in rows)
    return {"baseline_commit": BASELINE, "measurement": "cumulative serialized MockProvider-bound requests, estimated tokens",
            "historical_reference": {"baseline": 148531, "optimized": 89836, "reduction_percent": 39.52},
            "historical_comparability": "Reference workload definitions and serialized-message accounting were unavailable; this run uses 20 bounded AgentLoop scenarios and the exact baseline commit.",
            "aggregate": {"baseline_estimated_input": before, "optimized_estimated_input": after,
                          "estimated_tokens_saved": before - after,
                          "reduction_percent": round(100 * (before - after) / max(1, before), 2),
                          "baseline_requests": sum(row["baseline_provider_requests"] for row in rows),
                          "optimized_requests": sum(row["optimized_provider_requests"] for row in rows),
                          "all_context_retained": all(row["optimized_context_retained"] for row in rows),
                          "all_tool_protocols_correct": all(row["optimized_tool_protocol_correct"] for row in rows)},
            "workloads": rows}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-output", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--regression-root", type=Path, help="Optional preserved Phase 1.2C source snapshot for a three-way comparison")
    parser.add_argument("--phase12c1-commit", default="HEAD", help="Commit containing the corrected Phase 1.2C.1 implementation (default: HEAD)")
    parser.add_argument("--ablations", action="store_true", help="Run isolated current-branch component ablations")
    parser.add_argument("--quality-matched", action="store_true", help="Run three-way comparison with identical explicit source evidence")
    parser.add_argument("--output", type=Path, help="Optional report path; defaults to the Phase 1.2C.1 report location")
    args = parser.parse_args()
    if args.worker_root:
        os.environ["MANTIS_OFFLINE_MODE"] = "1"
        asyncio.run(run_worker(args.worker_root.resolve(), args.worker_output.resolve()))
        return
    with tempfile.TemporaryDirectory(prefix="mantis-token-baseline-") as temp_dir:
        temp = Path(temp_dir)
        archive = temp / "baseline.tar"
        with archive.open("wb") as stream:
            subprocess.run(["git", "archive", "--format=tar", BASELINE], cwd=ROOT, stdout=stream, check=True)
        extracted = temp / "baseline"
        extracted.mkdir()
        with tarfile.open(archive) as bundle:
            bundle.extractall(extracted, filter="data")
        c1_archive = temp / "phase12c1.tar"
        subprocess.run(["git", "archive", "--format=tar", args.phase12c1_commit], cwd=ROOT, stdout=c1_archive.open("wb"), check=True)
        c1_root = temp / "phase12c1-corrected"
        c1_root.mkdir()
        with tarfile.open(c1_archive) as bundle:
            bundle.extractall(c1_root, filter="data")
        implementations = [("baseline", extracted)]
        if args.regression_root:
            implementations.append(("pre_fix_regression", args.regression_root.resolve()))
        implementations.append(("phase12c1_corrected", c1_root))
        implementations.append(("optimized", ROOT))
        outputs: dict[str, list[dict[str, Any]]] = {}
        for name, repo in implementations:
            destination = temp / f"{name}.json"
            subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker-root", str(repo), "--worker-output", str(destination)], cwd=repo, check=True, env={**os.environ, "MANTIS_OFFLINE_MODE": "1"})
            outputs[name] = json.loads(destination.read_text(encoding="utf-8"))
        baseline_rows = outputs["baseline"]
        corrected_rows = outputs["optimized"]
        c1_rows = outputs["phase12c1_corrected"]
        report = compare_rows(baseline_rows, corrected_rows)
        report["phase12c1_corrected_source"] = {
            "commit": subprocess.check_output(["git", "rev-parse", args.phase12c1_commit], cwd=ROOT, text=True).strip(),
            "estimated_input": sum(row["estimated_input_before"] for row in c1_rows),
            "provider_requests": sum(row["provider_requests"] for row in c1_rows),
            "retry_count": sum(row["retry_count"] for row in c1_rows),
            "source_isolated": all(row["equivalence"]["backend_import_isolated"] for row in c1_rows),
        }
        for row, c1_row in zip(report["workloads"], c1_rows, strict=True):
            row["phase12c1_corrected_estimated_input"] = c1_row["estimated_input_before"]
            row["phase12c1_corrected_requests"] = c1_row["provider_requests"]
            row["phase12c1_corrected_retry_count"] = c1_row["retry_count"]
            row["phase12c1_corrected_latency_ms"] = c1_row["latency_ms"]
            row["phase12c1_corrected_peak_memory_bytes"] = c1_row["peak_traced_memory_bytes"]
        report["optimized_savings_vs_phase12c1_corrected"] = report["phase12c1_corrected_source"]["estimated_input"] - report["aggregate"]["optimized_estimated_input"]
        report["optimized_savings_vs_phase12c1_corrected_percent"] = round(
            100 * report["optimized_savings_vs_phase12c1_corrected"] / max(1, report["phase12c1_corrected_source"]["estimated_input"]), 2
        )
        if args.regression_root:
            regression = outputs["pre_fix_regression"]
            for row, regression_row in zip(report["workloads"], regression, strict=True):
                row["pre_fix_regression_estimated_input"] = regression_row["estimated_input_before"]
                row["pre_fix_regression_requests"] = regression_row["provider_requests"]
                row["pre_fix_regression_retry_count"] = regression_row["retry_count"]
                row["pre_fix_regression_latency_ms"] = regression_row["latency_ms"]
                row["pre_fix_regression_peak_traced_memory_bytes"] = regression_row["peak_traced_memory_bytes"]
            report["pre_fix_regression_implementation"] = {
                "estimated_input": sum(row["estimated_input_before"] for row in regression),
                "requests": sum(row["provider_requests"] for row in regression),
                "retry_count": sum(row["retry_count"] for row in regression),
                "latency_ms_average": round(sum(row["latency_ms"] for row in regression) / len(regression), 3),
                "peak_memory_bytes_max": max(row["peak_traced_memory_bytes"] for row in regression),
                "source_isolated": all(row["equivalence"]["backend_import_isolated"] for row in regression),
            }
            report["optimized_savings_vs_pre_fix_regression"] = report["pre_fix_regression_implementation"]["estimated_input"] - report["aggregate"]["optimized_estimated_input"]
            report["optimized_savings_vs_pre_fix_regression_percent"] = round(100 * report["optimized_savings_vs_pre_fix_regression"] / max(1, report["pre_fix_regression_implementation"]["estimated_input"]), 2)
        attribution = {}
        for implementation, _repo in implementations:
            rows = outputs[implementation]
            totals = {name: 0 for name in _COMPONENTS}
            for workload in rows:
                for request in workload["requests"]:
                    for name, value in request["components"].items():
                        totals[name] += value
            attribution[implementation] = totals
        report["component_attribution"] = attribution
        report["equivalence_checks"] = {
            name: all(
                left["equivalence"][name] == right["equivalence"][name]
                for left, right in zip(baseline_rows, corrected_rows, strict=True)
            )
            for name in ("workspace_sha256", "task_sha256", "history_sha256", "script_sha256", "profile", "index_ready", "provider_cache")
        }
        report["equivalence_checks"]["baseline_source_isolated"] = all(row["equivalence"]["backend_import_isolated"] for row in baseline_rows)
        report["equivalence_checks"]["phase12c1_source_isolated"] = report["phase12c1_corrected_source"]["source_isolated"]
        report["equivalence_checks"]["optimized_source_isolated"] = all(row["equivalence"]["backend_import_isolated"] for row in corrected_rows)
        report["source_provenance"] = {
            "baseline_commit": BASELINE,
            "phase12c1_corrected_commit": report["phase12c1_corrected_source"]["commit"],
            "phase12c2_working_root": str(ROOT),
            "pre_fix_regression_root": str(args.regression_root.resolve()) if args.regression_root else None,
        }
        if args.ablations:
            ablation_report = {}
            for mode in ("conversation_compaction", "tool_output_compression", "ranked_retrieval", "context_deduplication", "context_deduplication_off", "adaptive_gateway_budget"):
                destination = temp / f"ablation-{mode}.json"
                subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--worker-root", str(ROOT), "--worker-output", str(destination)],
                    cwd=ROOT, check=True,
                    env={**os.environ, "MANTIS_OFFLINE_MODE": "1", "MANTIS_BENCH_COMPONENT_MODE": mode, "MANTIS_BENCH_FAST": "1"},
                )
                rows = json.loads(destination.read_text(encoding="utf-8"))
                ablation_tokens = sum(row["estimated_input_before"] for row in rows)
                ablation_report[mode] = {
                    "estimated_input": ablation_tokens,
                    "delta_vs_original_baseline": ablation_tokens - report["aggregate"]["baseline_estimated_input"],
                    "provider_requests": sum(row["provider_requests"] for row in rows),
                    "retry_count": sum(row["retry_count"] for row in rows),
                    "retrieved_files": sum(row["context_retrieval"]["files"] for row in rows),
                    "retrieved_snippets": sum(row["context_retrieval"]["snippets"] for row in rows),
                    "workloads": rows,
                }
            ablation_report["combined"] = {
                    "estimated_input": report["aggregate"]["optimized_estimated_input"],
                "delta_vs_original_baseline": report["aggregate"]["optimized_estimated_input"] - report["aggregate"]["baseline_estimated_input"],
                "provider_requests": report["aggregate"]["optimized_requests"],
            }
            ablation_report["context_deduplication_tokens_saved"] = (
                ablation_report["context_deduplication_off"]["estimated_input"]
                - ablation_report["context_deduplication"]["estimated_input"]
            )
            report["component_ablation"] = ablation_report
        if args.quality_matched:
            quality_rows = []
            for name, repo in implementations:
                destination = temp / f"quality-{name}.json"
                subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--worker-root", str(repo), "--worker-output", str(destination)],
                    cwd=repo, check=True,
                env={**os.environ, "MANTIS_OFFLINE_MODE": "1", "MANTIS_BENCH_COMPONENT_MODE": "quality_matched", "MANTIS_BENCH_FAST": "1"},
                )
                quality_rows.append(json.loads(destination.read_text(encoding="utf-8")))
            quality_report = compare_rows(quality_rows[0], quality_rows[-1])
            quality_report["phase12c1_corrected_estimated_input"] = sum(row["estimated_input_before"] for row in quality_rows[-2])
            quality_report["savings_vs_phase12c1_corrected"] = quality_report["phase12c1_corrected_estimated_input"] - quality_report["aggregate"]["optimized_estimated_input"]
            quality_report["savings_vs_phase12c1_corrected_percent"] = round(
                100 * quality_report["savings_vs_phase12c1_corrected"] / max(1, quality_report["phase12c1_corrected_estimated_input"]), 2
            )
            if args.regression_root:
                quality_report["pre_fix_regression_estimated_input"] = sum(row["estimated_input_before"] for row in quality_rows[1])
                quality_report["savings_vs_pre_fix_regression"] = quality_report["pre_fix_regression_estimated_input"] - quality_report["aggregate"]["optimized_estimated_input"]
                quality_report["savings_vs_pre_fix_regression_percent"] = round(100 * quality_report["savings_vs_pre_fix_regression"] / max(1, quality_report["pre_fix_regression_estimated_input"]), 2)
            report["quality_matched_comparison"] = quality_report
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from backend.services.context_retention import (
            build_long_history_scenarios, build_scenarios, verify_long_history_scenario, verify_scenario,
        )
        retention_matrix = [verify_scenario(item) for item in build_scenarios()]
        long_history_matrix = [verify_long_history_scenario(item) for item in build_long_history_scenarios()]
        report["context_retention"] = {
            "passed": sum(item["passed"] for item in retention_matrix),
            "total": len(retention_matrix),
            "matrix": retention_matrix,
        }
        report["long_history_retention"] = {
            "passed": sum(item["passed"] for item in long_history_matrix),
            "total": len(long_history_matrix),
            "matrix": long_history_matrix,
        }
        destination = (args.output.resolve() if args.output else ROOT / "benchmarks" / ("token_optimization_phase12c1_results.json" if args.regression_root else "token_optimization_phase12_diagnostic_results.json"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report["aggregate"], indent=2))
        print(f"Wrote {destination}")


if __name__ == "__main__":
    main()
