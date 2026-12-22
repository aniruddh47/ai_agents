"""Autonomous test proposal and execution workflow for applied code changes."""

from __future__ import annotations

import json
import re
import os
import tempfile
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.agents.development.schemas import ChangeSet, ProposedChange
from backend.providers.model_gateway import ModelGateway
from backend.services.edit_service import EditService
from backend.services.test_explorer_service import TestExplorerService
from backend.services.workspace_service import WorkspaceService


class AutonomousTestingService:
    def __init__(
        self,
        workspace_service: WorkspaceService,
        test_explorer: TestExplorerService,
        edit_service: EditService,
        gateway: ModelGateway,
    ) -> None:
        self.workspace_service = workspace_service
        self.test_explorer = test_explorer
        self.edit_service = edit_service
        self.gateway = gateway
        self._workflows: dict[str, dict[str, Any]] = {}
        self._store_path = Path(tempfile.gettempdir()) / "Mantis" / "autonomous-testing.json"
        self._store_path.parent.mkdir(parents=True, exist_ok=True)
        self._store_lock = threading.RLock()
        self._load()

    def _load(self) -> None:
        if not self._store_path.exists():
            return
        try:
            payload = json.loads(self._store_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                self._workflows = {key: value for key, value in payload.items() if isinstance(value, dict)}
        except (OSError, json.JSONDecodeError):
            self._workflows = {}

    def _save(self) -> None:
        with self._store_lock:
            temporary = self._store_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self._workflows, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, self._store_path)

    async def propose(
        self,
        *,
        workspace_id: str,
        changed_paths: list[str],
        profile: str = "auto",
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id)
        discovered = self.test_explorer.discover(workspace_id)
        framework = discovered["framework"]
        if framework == "unknown":
            return {
                "workflow_id": None,
                "framework": framework,
                "status": "framework_unavailable",
                "message": "No supported testing framework was detected. Approve a framework setup before test-file generation.",
                "test_cases": [],
            }

        code_sections: list[str] = []
        for relative in changed_paths[:20]:
            try:
                content, _ = self.workspace_service.read_file(workspace_id, relative)
            except Exception:
                continue
            code_sections.append(f"--- {relative} ---\n{content[:50_000]}")

        prompt = (
            "Generate relevant tests for the actual code below. "
            "Return only a JSON object with test_files and test_cases. "
            "test_files is an array of {path, content}; test_cases is an array of "
            "{name, objective, input, expected_output}. "
            "Use the existing framework and project conventions. Never weaken assertions "
            "or create tests that only assert a constant. Avoid secrets and production operations.\n\n"
            f"Framework: {framework}\n\n" + "\n\n".join(code_sections)
        )
        response = await self.gateway.complete(
            [{"role": "system", "content": "You are Mantis's test-generation agent. Return valid JSON only."},
             {"role": "user", "content": prompt}],
            profile=profile,
            allow_fallback=True,
        )
        payload = self._parse_json(response.content)
        test_files = payload.get("test_files") if isinstance(payload, dict) else None
        test_cases = payload.get("test_cases") if isinstance(payload, dict) else None
        if not isinstance(test_files, list) or not test_files:
            return {
                "workflow_id": None,
                "framework": framework,
                "status": "generation_failed",
                "message": "The model did not produce usable test files. No files were created.",
                "test_cases": test_cases if isinstance(test_cases, list) else [],
            }

        workflow_id = uuid4().hex
        changes: list[ProposedChange] = []
        normalized_files: list[dict[str, str]] = []
        for item in test_files:
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            content = item.get("content")
            if not isinstance(path, str) or not isinstance(content, str):
                continue
            normalized = path.replace("\\", "/").lstrip("/")
            if not normalized or normalized.startswith("../") or ".." in Path(normalized).parts:
                continue
            normalized_files.append({"path": normalized, "content": content})
            original = ""
            try:
                original, _ = self.workspace_service.read_file(workspace_id, normalized)
            except Exception:
                pass
            changes.append(
                ProposedChange(
                    path=normalized,
                    change_type="modify" if original else "create",
                    original_hash=__import__("hashlib").sha256(original.encode()).hexdigest() if original else None,
                    proposed_content=content,
                    explanation="Autonomous test generated for changed code.",
                    additions=len(content.splitlines()),
                    deletions=len(original.splitlines()) if original else 0,
                )
            )
        if not changes:
            return {
                "workflow_id": None,
                "framework": framework,
                "status": "generation_failed",
                "message": "No safe test file paths were produced.",
                "test_cases": [],
            }

        task_id = uuid4().hex
        change_set = ChangeSet(
            task_id=task_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            instruction="Create and execute generated tests for the changed code.",
            summary=f"Proposed {len(changes)} test file(s) using {framework}.",
            changes=changes,
            model_used=response.model_used,
            usage=response.usage.model_dump(),
            latency_ms=response.latency_ms,
        )
        self.edit_service.register(change_set)
        self._workflows[workflow_id] = {
            "workflow_id": workflow_id,
            "workspace_id": workspace_id,
            "conversation_id": conversation_id,
            "changed_paths": changed_paths,
            "framework": framework,
            "test_cases": test_cases if isinstance(test_cases, list) else [],
            "test_files": normalized_files,
            "proposal_task_id": task_id,
            "status": "awaiting_approval",
            "attempt": 0,
            "max_attempts": 3,
        }
        self._save()
        return self._workflows[workflow_id] | {
            "proposal": change_set.model_dump(mode="json"),
        }

    async def run(self, workflow_id: str) -> dict[str, Any]:
        workflow = self._workflows.get(workflow_id)
        if not workflow:
            raise KeyError("Unknown autonomous testing workflow")
        proposal = self.edit_service.proposals.get(workflow["proposal_task_id"])
        if proposal is None or proposal.status != "applied" or any(change.status != "applied" for change in proposal.changes):
            workflow["status"] = "awaiting_test_approval"
            workflow["message"] = "The generated test files must be approved and applied before execution."
            self._save()
            return workflow
        workspace_id = workflow["workspace_id"]
        test_files = [item["path"] for item in workflow["test_files"]]
        results: list[dict[str, Any]] = []
        for path in test_files:
            try:
                results.append(await self.test_explorer.run(workspace_id, path))
            except Exception as exc:
                results.append({"status": "failed_to_run", "path": path, "error": str(exc)})
        workflow["attempt"] = int(workflow.get("attempt", 0)) + 1
        if results and all(item.get("status") == "passed" for item in results):
            workflow["status"] = "passed"
        elif workflow["attempt"] >= int(workflow.get("max_attempts", 3)):
            workflow["status"] = "retry_limit_reached"
        else:
            workflow["status"] = "failed"
        workflow["results"] = results
        if workflow["status"] in {"failed", "retry_limit_reached"}:
            workflow["failure_analysis"] = await self._analyze_failures(workflow, profile="auto")
        self._save()
        return workflow

    async def _analyze_failures(self, workflow: dict[str, Any], *, profile: str) -> dict[str, Any]:
        output = "\n\n".join(
            f"{item.get('path', 'test')}: {item.get('output', item.get('error', ''))}"
            for item in workflow.get("results", [])
        )[:60_000]
        code = []
        for relative in workflow.get("changed_paths", [])[:20]:
            try:
                content, _ = self.workspace_service.read_file(workflow["workspace_id"], relative)
                code.append(f"--- {relative} ---\n{content[:50_000]}")
            except Exception:
                continue
        prompt = (
            "Analyze the test failures below. Return only JSON with root_cause, category, "
            "application_defect (boolean), test_defect (boolean), recommendation, and affected_files "
            "(array). Do not recommend weakening assertions or hiding failures.\n\n"
            f"Changed code:\n{chr(10).join(code)}\n\nTest output:\n{output}"
        )
        try:
            response = await self.gateway.complete(
                [{"role": "system", "content": "You are Mantis's test failure analyst. Return valid JSON only."},
                 {"role": "user", "content": prompt}],
                profile=profile,
                allow_fallback=True,
            )
            parsed = self._parse_json(response.content)
        except Exception:
            parsed = {}
        return parsed or {
            "root_cause": "The failure analysis response was not valid JSON.",
            "category": "analysis_error",
            "application_defect": False,
            "test_defect": False,
            "recommendation": "Review the test output manually.",
            "affected_files": [],
        }

    async def propose_correction(self, workflow_id: str, *, profile: str = "auto") -> dict[str, Any]:
        workflow = self._workflows.get(workflow_id)
        if not workflow:
            raise KeyError("Unknown autonomous testing workflow")
        if workflow.get("status") not in {"failed", "retry_limit_reached"}:
            raise ValueError("A correction proposal is only available after a failed test run")
        analysis = workflow.get("failure_analysis", {})
        code = []
        for relative in workflow.get("changed_paths", [])[:20]:
            try:
                content, _ = self.workspace_service.read_file(workflow["workspace_id"], relative)
                code.append(f"--- {relative} ---\n{content[:50_000]}")
            except Exception:
                continue
        test_output = "\n\n".join(
            f"{item.get('path', 'test')}: {item.get('output', item.get('error', ''))}"
            for item in workflow.get("results", [])
        )[:60_000]
        prompt = (
            "Propose safe corrected files for the failure below. Return only JSON with "
            "changes (array of {path, content, reason}) and summary. Only propose changes "
            "supported by the failure and requirements. Never weaken assertions.\n\n"
            f"Analysis: {json.dumps(analysis)}\n\nChanged code:\n{chr(10).join(code)}\n\n"
            f"Test output:\n{test_output}"
        )
        response = await self.gateway.complete(
            [{"role": "system", "content": "You are Mantis's correction agent. Return valid JSON only."},
             {"role": "user", "content": prompt}],
            profile=profile,
            allow_fallback=True,
        )
        payload = self._parse_json(response.content)
        changes = payload.get("changes") if isinstance(payload, dict) else None
        if not isinstance(changes, list) or not changes:
            return {"workflow_id": workflow_id, "status": "correction_generation_failed", "message": "No safe correction changes were generated.", "test_cases": []}

        proposed: list[ProposedChange] = []
        for item in changes:
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            content = item.get("content")
            if not isinstance(path, str) or not isinstance(content, str):
                continue
            normalized = path.replace("\\", "/").lstrip("/")
            if not normalized or normalized.startswith("../") or ".." in Path(normalized).parts:
                continue
            try:
                original, _ = self.workspace_service.read_file(workflow["workspace_id"], normalized)
            except Exception:
                original = ""
            proposed.append(
                ProposedChange(
                    path=normalized,
                    change_type="modify" if original else "create",
                    original_hash=__import__("hashlib").sha256(original.encode()).hexdigest() if original else None,
                    proposed_content=content,
                    explanation=str(item.get("reason") or "Proposed correction for a failed autonomous test."),
                    additions=len(content.splitlines()),
                    deletions=len(original.splitlines()) if original else 0,
                )
            )
        if not proposed:
            return {"workflow_id": workflow_id, "status": "correction_generation_failed", "message": "No safe correction paths were generated.", "test_cases": []}
        task_id = uuid4().hex
        change_set = ChangeSet(
            task_id=task_id,
            workspace_id=workflow["workspace_id"],
            conversation_id=workflow.get("conversation_id"),
            instruction="Apply the approved correction for failed autonomous tests.",
            summary=str(payload.get("summary") or "Proposed correction for failed autonomous tests."),
            changes=proposed,
            model_used=response.model_used,
            usage=response.usage.model_dump(),
            latency_ms=response.latency_ms,
        )
        self.edit_service.register(change_set)
        workflow["correction_proposal_task_id"] = task_id
        workflow["status"] = "awaiting_correction_approval"
        self._save()
        return {"workflow_id": workflow_id, "status": "awaiting_correction_approval", "proposal": change_set.model_dump(mode="json"), "analysis": analysis}

    @staticmethod
    def _parse_json(content: str) -> dict[str, Any]:
        text = content.strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S | re.I)
        if fenced:
            text = fenced.group(1)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                try:
                    parsed = json.loads(text[start:end + 1])
                except json.JSONDecodeError:
                    return {}
            else:
                return {}
        return parsed if isinstance(parsed, dict) else {}
