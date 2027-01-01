"""Workspace-scoped test discovery and execution for the Mantis Test Explorer."""

from __future__ import annotations

import ast
import asyncio
import os
import re
import subprocess
import shutil
import sys
import time
from uuid import uuid4
from pathlib import Path
from typing import Any
from collections import defaultdict
from contextlib import suppress

from backend.services.execution_service import ExecutionError
from backend.services.workspace_service import WorkspaceService
from backend.services.process_environment import sanitized_process_environment


class TestExplorerService:
    __test__ = False
    timeout_seconds = 120
    max_output_bytes = 1_000_000

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service
        self._running: dict[str, asyncio.subprocess.Process] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}

    def discover(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id)
        files = [item.path for item in self.workspace_service.list_files(workspace_id)
                 if item.kind == "file" and self._is_test_file(item.path)]
        framework = self._framework(root, files)
        tests: list[dict[str, Any]] = []
        for relative in files[:2_000]:
            try:
                content, _ = self.workspace_service.read_file(workspace_id, relative)
            except Exception:
                continue
            names = self._case_names(relative, content)
            tests.append({"path": relative, "cases": names})
        available = framework != "unknown"
        if framework in {"pytest", "unittest"}:
            available = importlib_util_find("pytest" if framework == "pytest" else "unittest")
        elif framework in {"vitest", "jest"}:
            available = any((root / "node_modules" / ".bin" / name).exists() for name in ("vitest", "jest", "vitest.cmd", "jest.cmd"))
        elif framework == "node":
            available = shutil.which("node") is not None
        return {"framework": framework, "runner_available": available, "files": tests,
                "message": None if available else "Install the configured test runner in this workspace before running tests."}

    def dependency_graph(self, workspace_id: str, *, limit: int = 2_000) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id)
        files = [item.path for item in self.workspace_service.list_files(workspace_id)
                 if item.kind == "file" and Path(item.path).suffix.casefold() in {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}][:max(1, min(limit, 5_000))]
        known = set(files)
        nodes = [{"id": path, "label": Path(path).name, "kind": Path(path).suffix.lstrip(".")} for path in files]
        edges: set[tuple[str, str]] = set()
        for source in files:
            try:
                content, _ = self.workspace_service.read_file(workspace_id, source)
            except Exception:
                continue
            imports: list[tuple[str, int]] = []
            if source.endswith(".py"):
                try:
                    tree = ast.parse(content)
                    for item in ast.walk(tree):
                        if isinstance(item, ast.Import):
                            imports.extend((name.name, 0) for name in item.names)
                        elif isinstance(item, ast.ImportFrom) and item.module:
                            imports.append((item.module, item.level))
                except SyntaxError:
                    pass
                base = Path(source).parent
                for module, level in imports:
                    candidate = module.replace(".", "/")
                    module_base = base
                    for _ in range(max(0, level - 1)):
                        module_base = module_base.parent
                    if level:
                        candidate = (module_base / candidate).as_posix()
                    local = next((name for name in (f"{candidate}.py", f"{candidate}/__init__.py") if name in known), None)
                    if local:
                        edges.add((source, local))
            else:
                for match in re.finditer(r"(?:from\s+|import\s*|require\s*\(\s*)['\"](\.{1,2}/[^'\"]+)['\"]", content):
                    base = Path(source).parent
                    path = (base / match.group(1)).as_posix()
                    local = next((name for name in (path, *(f"{path}{ext}" for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")), *(f"{path}/index{ext}" for ext in (".ts", ".tsx", ".js", ".jsx"))) if name in known), None)
                    if local:
                        edges.add((source, local))
        adjacency: dict[str, list[str]] = defaultdict(list)
        for left, right in edges:
            adjacency[left].append(right)
        cycles: list[list[str]] = []
        states: dict[str, int] = {}
        for start in files:
            if states.get(start, 0):
                continue
            path_stack = [start]
            positions = {start: 0}
            states[start] = 1
            iterators = [iter(adjacency.get(start, []))]
            while iterators:
                try:
                    target = next(iterators[-1])
                    state = states.get(target, 0)
                    if state == 0:
                        states[target] = 1
                        positions[target] = len(path_stack)
                        path_stack.append(target)
                        iterators.append(iter(adjacency.get(target, [])))
                    elif state == 1 and target in positions:
                        cycle = path_stack[positions[target]:]
                        if len(cycle) > 1 and cycle not in cycles and cycle[:1] + cycle[1:] not in cycles:
                            cycles.append(cycle)
                except StopIteration:
                    node = path_stack.pop()
                    positions.pop(node, None)
                    states[node] = 2
                    iterators.pop()
        return {"nodes": nodes, "edges": [{"source": left, "target": right} for left, right in sorted(edges)],
                "cycles": cycles[:200], "truncated": len(files) >= limit}

    async def run(self, workspace_id: str, path: str | None = None, case: str | None = None, *, request_id: str | None = None) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id)
        discovered = self.discover(workspace_id)
        framework = discovered["framework"]
        if not discovered["runner_available"]:
            raise ExecutionError(discovered["message"] or "No supported test runner is configured", code="test_runner_unavailable")
        allowed = {item["path"]: item for item in discovered["files"]}
        if path and path not in allowed:
            raise ExecutionError("Select a test file discovered in this workspace", code="invalid_test_path")
        targets = [path] if path else list(allowed)
        if not targets:
            raise ExecutionError("No test files were discovered in this workspace", code="no_tests_found")
        if case and (not path or case not in allowed[path]["cases"]):
            raise ExecutionError("Select a test case discovered in the selected file", code="invalid_test_case")
        started = time.perf_counter()
        if framework in {"pytest", "unittest"}:
            command = [sys.executable, "-m", "pytest", "-q", *(f"{target}::{case}" if case else target for target in targets)]
        elif framework in {"vitest", "jest"}:
            runner = framework
            script = root / "node_modules" / ".bin" / (runner + (".cmd" if os.name == "nt" else ""))
            if not script.exists():
                raise ExecutionError(f"{runner} is not installed in this workspace", code="test_runner_unavailable")
            command = [str(script), *( (["run"] if runner == "vitest" else ["--runInBand"]) + targets)]
            if case:
                command.extend(["-t" if runner == "vitest" else "--testNamePattern", case])
            if os.name == "nt":
                command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", subprocess.list2cmdline(command)]
        elif framework == "node":
            # node:test is included with supported Node versions and avoids an
            # npm install for plain JavaScript/HTML projects.
            node = shutil.which("node")
            if not node:
                raise ExecutionError("Node.js is required to run generated JavaScript tests", code="test_runner_unavailable")
            command = [node, "--test", *targets]
            if case:
                command.extend(["--test-name-pattern", case])
        else:
            raise ExecutionError("The detected test framework is not supported by Test Explorer", code="test_runner_unsupported")
        environment = sanitized_process_environment()
        kwargs: dict[str, Any] = {"cwd": str(root), "env": environment,
                                  "stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.STDOUT}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(__import__("subprocess"), "CREATE_NEW_PROCESS_GROUP", 0)
        process = await asyncio.create_subprocess_exec(*command, **kwargs)
        request_id = request_id or uuid4().hex
        cancel_event = asyncio.Event()
        self._running[request_id] = process
        self._cancel_events[request_id] = cancel_event
        async def read_bounded() -> tuple[bytes, int]:
            captured = bytearray()
            total = 0
            if process.stdout is not None:
                while chunk := await process.stdout.read(8192):
                    total += len(chunk)
                    if len(captured) < self.max_output_bytes:
                        captured.extend(chunk[:self.max_output_bytes - len(captured)])
            return bytes(captured), total

        reader = asyncio.create_task(read_bounded())
        wait_task = asyncio.create_task(process.wait())
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, _ = await asyncio.wait({wait_task, cancel_task}, timeout=self.timeout_seconds, return_when=asyncio.FIRST_COMPLETED)
            if cancel_task in done and cancel_event.is_set():
                await self._terminate(process)
                await wait_task
                output, output_size = await self._read_after_stop(reader)
                status = "cancelled"
            elif wait_task not in done:
                await self._terminate(process)
                await wait_task
                output, output_size = await self._read_after_stop(reader)
                status = "timed_out"
            else:
                output, output_size = await reader
                status = "passed" if process.returncode == 0 else "failed"
        finally:
            cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)
            self._running.pop(request_id, None)
            self._cancel_events.pop(request_id, None)
        text = output[:self.max_output_bytes].decode("utf-8", errors="replace")
        return {"status": status, "framework": framework, "path": path, "case": case,
                "exit_code": process.returncode, "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "output": text, "truncated": output_size > self.max_output_bytes}

    async def _read_after_stop(self, reader: asyncio.Task[tuple[bytes, int]]) -> tuple[bytes, int]:
        try:
            return await asyncio.wait_for(reader, timeout=2)
        except asyncio.TimeoutError:
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
            return b"", 0

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        if os.name == "nt":
            await asyncio.to_thread(subprocess.run, ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if process.returncode is None:
            process.kill()
        with suppress(Exception):
            await asyncio.wait_for(process.wait(), timeout=5)

    async def cancel(self, request_id: str) -> bool:
        event = self._cancel_events.get(request_id)
        if event is None:
            return False
        event.set()
        return True

    @staticmethod
    def _is_test_file(path: str) -> bool:
        lower = path.casefold()
        name = Path(path).name.casefold()
        return ("/tests/" in f"/{lower}/" or "/test/" in f"/{lower}/" or
                name.startswith("test_") or ".test." in name or ".spec." in name)

    @staticmethod
    def _case_names(path: str, content: str) -> list[str]:
        if path.casefold().endswith(".py"):
            try:
                tree = ast.parse(content)
                return [node.name for node in ast.walk(tree)
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")][:500]
            except SyntaxError:
                return re.findall(r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(", content, re.M)[:500]
        names = re.findall(r"\b(?:it|test)\s*\(\s*(['\"`])([^'\"`\n]+)\1", content)
        return [item[1] for item in names[:500]]

    @staticmethod
    def _framework(root: Path, test_files: list[str]) -> str:
        package = root / "package.json"
        if package.is_file():
            try:
                text = package.read_text(encoding="utf-8").casefold()
            except (OSError, UnicodeDecodeError):
                text = ""
            if "vitest" in text:
                return "vitest"
            if "jest" in text or "testing-library" in text:
                return "jest"
        if any((root / name).exists() for name in ("pytest.ini", "conftest.py")):
            return "pytest"
        pyproject = root / "pyproject.toml"
        if pyproject.is_file():
            try:
                text = pyproject.read_text(encoding="utf-8").casefold()
            except (OSError, UnicodeDecodeError):
                text = ""
            if "pytest" in text:
                return "pytest"
            if "unittest" in text:
                return "unittest"
        if any(path.casefold().endswith(".py") for path in test_files):
            return "pytest"
        if any(path.casefold().endswith((".js", ".mjs", ".cjs")) for path in test_files):
            return "node"
        return "unknown"


def importlib_util_find(name: str) -> bool:
    from importlib.util import find_spec
    try:
        return find_spec(name) is not None
    except (ImportError, ValueError):
        return False
