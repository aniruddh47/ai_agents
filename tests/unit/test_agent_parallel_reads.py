import asyncio
import json
import threading
import time
from types import SimpleNamespace

from backend.services.agent_loop import AgentLoop
from backend.services.workspace_service import WorkspaceService


class _Gateway:
    def __init__(self):
        self.calls = 0

    async def complete(self, *_args, **_kwargs):
        self.calls += 1
        if self.calls == 1:
            tool_calls = [
                {"id": "read-a", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.py"})}},
                {"id": "read-b", "function": {"name": "read_file", "arguments": json.dumps({"path": "b.py"})}},
            ]
        else:
            tool_calls = [{"id": "finish", "function": {"name": "finish", "arguments": json.dumps({"summary": "done"})}}]
        return SimpleNamespace(
            content="",
            tool_calls=tool_calls,
            model_used="test-model",
            usage=SimpleNamespace(model_dump=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}),
        )


class _WebGateway:
    def __init__(self):
        self.calls = 0

    async def complete(self, *_args, **_kwargs):
        self.calls += 1
        if self.calls == 1:
            tool_calls = [{"id": "search", "function": {"name": "web_search", "arguments": json.dumps({"queries": ["React useEffect docs", "TypeScript fetch docs"]})}}]
        else:
            tool_calls = [{"id": "finish", "function": {"name": "finish", "arguments": json.dumps({"summary": "Used current documentation."})}}]
        return SimpleNamespace(
            content="",
            tool_calls=tool_calls,
            model_used="test-model",
            usage=SimpleNamespace(model_dump=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}),
        )


class _WebSearch:
    def __init__(self):
        self.queries = []

    async def search(self, query, *, max_results, user_key):
        self.queries.append((query, max_results, user_key))
        return [{"title": f"Official {query}", "url": f"https://docs.example.com/{len(self.queries)}", "snippet": "Docs", "source": "docs.example.com"}]


def test_independent_read_tools_execute_concurrently(tmp_path):
    (tmp_path / "a.py").write_text("a", encoding="utf-8")
    (tmp_path / "b.py").write_text("b", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    gateway = _Gateway()
    loop = AgentLoop(gateway, workspace, object())
    lock = threading.Lock()
    active = 0
    peak_active = 0

    def slow_dispatch(*_args):
        nonlocal active, peak_active
        with lock:
            active += 1
            peak_active = max(peak_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {"content": "read"}

    loop._dispatch = slow_dispatch
    result = asyncio.run(loop.run(
        task_id="parallel-read-test",
        workspace_id=workspace_id,
        task="Inspect both files",
        context="",
        progress=[],
        is_cancelled=lambda: False,
    ))

    assert result.summary == "done"
    assert peak_active == 2


def test_agent_runs_multiple_web_queries_and_returns_source_links():
    workspace = WorkspaceService()
    loop = AgentLoop(_WebGateway(), workspace, object())
    search = _WebSearch()
    progress = []
    result = asyncio.run(loop.run(
        task_id="web-search-test",
        workspace_id=None,
        task="Check current React and TypeScript documentation",
        context="",
        progress=progress,
        is_cancelled=lambda: False,
        extension_profile_id="profile-a",
        web_research_service=search,
    ))

    assert [item[0] for item in search.queries] == ["React useEffect docs", "TypeScript fetch docs"]
    assert all(item[2] == "profile-a" for item in search.queries)
    assert len(result.sources or []) == 2
    assert "Searching the internet" in progress
