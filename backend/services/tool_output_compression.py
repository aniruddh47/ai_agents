"""Tool-aware, JSON-preserving output reduction for model-facing transcripts."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any

from backend.services.conversation_context import estimate_tokens


def _trim_lines(value: str, *, max_lines: int, important=(), relevance: str = "", char_budget: int | None = None) -> str:
    lines = value.splitlines()
    if len(lines) <= max_lines and (char_budget is None or len(value) <= char_budget):
        return value
    edge_limit = 40 if char_budget is None else max(2, char_budget // 120)
    edge = max(1, min(40, max_lines // 4, edge_limit))
    keep = set(range(min(edge, len(lines))))
    keep.update(range(max(0, len(lines) - min(20, edge)), len(lines)))
    words = {word.casefold() for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]+", relevance) if len(word) >= 4}
    frequencies = Counter(
        word for line in lines
        for word in set(re.findall(r"[A-Za-z_][A-Za-z0-9_]+", line.casefold()))
    )
    words = {word for word in words if frequencies[word] <= max(3, len(lines) // 5)}
    priorities: dict[int, int] = {index: 20 for index in keep}
    for index, line in enumerate(lines):
        if any(marker in line.lower() for marker in important):
            priorities[index] = 100
        elif words.intersection(re.findall(r"[A-Za-z_][A-Za-z0-9_]+", line.casefold())):
            priorities[index] = max(priorities.get(index, 0), 80)
        elif re.match(r"\s*\d+[|:]\s*(?:async\s+)?(?:def|class|export\s+(?:function|class|interface|type))\b", line):
            # Keep a bounded sample of declarations. Treating every function
            # line as mandatory made generated files defeat the output limit.
            priorities[index] = max(priorities.get(index, 0), 10)

    def render(selected: set[int]) -> str:
        out: list[str] = []
        previous = -1
        for index in sorted(selected):
            if index > previous + 1:
                out.append(f"... {index - previous - 1} lines omitted ...")
            out.append(lines[index])
            previous = index
        if previous < len(lines) - 1:
            out.append(f"... {len(lines) - previous - 1} lines omitted ...")
        return "\n".join(out)

    selected = set(keep)
    # Add task-matching lines and diagnostics first, then a small sample of
    # declarations. Each addition is checked against the serialized budget.
    candidates = sorted((index for index in priorities if index not in selected), key=lambda index: (-priorities[index], index))
    used_chars = sum(len(lines[index]) + 16 for index in selected)
    for index in candidates:
        if len(selected) >= max_lines:
            break
        cost = len(lines[index]) + 16
        if char_budget is None or used_chars + cost <= char_budget:
            selected.add(index)
            used_chars += cost
    if char_budget is not None:
        # Long one-line/minified content cannot fit intact. Keep the line
        # number and bounded prefix/suffix with an explicit omission marker.
        removal_order = sorted(selected, key=lambda index: (priorities.get(index, 0), index < edge or index >= len(lines) - min(20, edge), -index))
        selected_render = render(selected)
        if len(selected_render) > char_budget:
            for index in removal_order:
                if len(selected_render) <= char_budget:
                    break
                selected.remove(index)
                selected_render = render(selected)
        rendered = render(selected)
        if len(rendered) > char_budget:
            for index in sorted(keep):
                if len(rendered) <= char_budget:
                    break
                selected.discard(index)
                rendered = render(selected)
        if len(rendered) > char_budget and char_budget > 80:
            return rendered[:char_budget // 2] + "\n... oversized source lines omitted; use start_line/end_line ...\n" + rendered[-(char_budget // 2):]
        return rendered
    return render(selected)


def compact_tool_output(name: str, result: dict[str, Any], *, seen_hashes: dict[str, str] | None = None,
                        max_chars: int = 12_000, relevance: str = "") -> tuple[dict[str, Any], dict[str, int]]:
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), default=str)
    original_chars = sum(len(part) for part in encoder.iterencode(result))
    identity = dict(result)
    identity.pop("cached", None)  # cache state does not change the returned file content
    hasher = hashlib.sha256()
    canonical_encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    for part in canonical_encoder.iterencode(identity):
        hasher.update(part.encode("utf-8"))
    digest = hasher.hexdigest()
    if seen_hashes is not None and digest in seen_hashes:
        compacted = {"duplicate_of": seen_hashes[digest], "content_hash": digest, "note": "Identical tool output already included in this run."}
        compacted_tokens = estimate_tokens([{"role": "tool", "content": compacted}])
        original_tokens = estimate_tokens([{"role": "tool", "content": result}])
        return compacted, {"duplicate_tokens": max(0, original_tokens - compacted_tokens), "truncated_tokens": 0}
    if seen_hashes is not None:
        seen_hashes[digest] = name
    value = dict(result)
    omitted_chars = 0
    if name == "read_file" and isinstance(value.get("content"), str):
        empty_content = dict(value)
        empty_content["content"] = ""
        overhead = len(json.dumps(empty_content, ensure_ascii=False, separators=(",", ":"), default=str)) + 64
        content_budget = max(200, max_chars - overhead - 240 * 3)
        value["content"] = _trim_lines(
            value["content"], max_lines=240,
            important=("error", "exception", "traceback", "failed", "warning", "assert", "TODO"),
            relevance=relevance, char_budget=content_budget,
        )
    elif name in {"search_code", "search_symbols"}:
        key = "results" if name == "search_code" else "symbols"
        rows = value.get(key)
        if isinstance(rows, list):
            value[key] = rows[:30 if name == "search_code" else 40]
            value["truncated"] = bool(value.get("truncated") or len(rows) > len(value[key]))
    elif name == "list_files" and isinstance(value.get("files"), list):
        value["files"] = value["files"][:200]
        value["truncated"] = bool(value.get("truncated") or len(result["files"]) > len(value["files"]))
    elif name == "git_diff" and isinstance(value.get("diff"), str):
        value["diff"] = _trim_lines(value["diff"], max_lines=350, important=("diff --git", "@@", "error", "failed"))
    elif name == "git_log" and isinstance(value.get("commits"), list):
        value["commits"] = value["commits"][:20]
    elif name == "run_command":
        for key in ("stdout", "stderr", "output"):
            if isinstance(value.get(key), str):
                value[key] = _trim_lines(value[key], max_lines=180, important=("error", "failed", "warning", "passed", "exit code"))
    compacted_text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if name == "read_file" and isinstance(value.get("content"), str):
        # Account for JSON escaping (notably embedded newlines) against the
        # actual tool-result string handed back to the model.
        for _ in range(3):
            overflow = len(compacted_text) - max_chars
            if overflow <= 0:
                break
            content_budget = max(100, len(value["content"]) - overflow - 48)
            value["content"] = _trim_lines(
                value["content"], max_lines=240,
                important=("error", "exception", "traceback", "failed", "warning", "assert", "TODO"),
                relevance=relevance, char_budget=content_budget,
            )
            compacted_text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    # Final JSON-bound guard: remove whole low-priority list entries, never cut
    # serialized JSON or mutate paths/diagnostic fields.
    while len(compacted_text) > max_chars:
        for key in ("results", "symbols", "files", "commits"):
            if isinstance(value.get(key), list) and len(value[key]) > 1:
                value[key].pop()
                value["truncated"] = True
                break
        else:
            # Retain structured diagnostics and report the oversize response;
            # callers may send it intact rather than corrupting JSON.
            break
        compacted_text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    omitted_chars = max(0, original_chars - len(compacted_text))
    return value, {"duplicate_tokens": 0, "truncated_tokens": omitted_chars // 4}
