"""Bounded, cancellable background coordination for workspace indexing."""

from __future__ import annotations

import asyncio
import inspect
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from backend.services.workspace_service import WorkspaceService


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class _Job:
    job_id: str
    workspace_id: str
    state: str = "queued"
    started_at: str | None = None
    completed_at: str | None = None
    files_discovered: int = 0
    files_processed: int = 0
    files_skipped: int = 0
    error_count: int = 0
    error: str | None = None
    index_version: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    task: asyncio.Task[Any] | None = None
    index_snapshot: dict[str, Any] = field(default_factory=dict)


class WorkspaceIndexCoordinator:
    """Runs the existing indexer off the event loop with one job per root."""

    def __init__(
        self,
        workspace_service: WorkspaceService,
        code_index: Any,
        *,
        max_workers: int = 2,
        max_files: int = 10_000,
        max_duration_seconds: float = 120.0,
        max_total_bytes: int = 100_000_000,
    ) -> None:
        self.workspace_service = workspace_service
        self.code_index = code_index
        self.max_files = max_files
        self.max_duration_seconds = max_duration_seconds
        self.max_total_bytes = max_total_bytes
        self._executor = ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="mantis-index")
        self._jobs: dict[str, _Job] = {}
        self._lock = threading.RLock()
        self._closed = False

    def schedule(self, workspace_id: str, *, force: bool = False) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = str(root).casefold()
        with self._lock:
            existing = self._jobs.get(key)
            if existing and existing.state in {"queued", "discovering", "indexing"}:
                return self.status(workspace_id)
            if self._closed:
                raise RuntimeError("Workspace indexing is shutting down")
            job = _Job(job_id=uuid.uuid4().hex, workspace_id=workspace_id, index_snapshot={"workspace_root": str(root)})
            self._jobs[key] = job
            job.task = asyncio.create_task(self._run(key, job), name=f"mantis-index-{job.job_id}")
            return self._as_status(job)

    def status(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = str(root).casefold()
        with self._lock:
            job = self._jobs.get(key)
            if job:
                if job.state in {"queued", "discovering", "indexing"}:
                    return self._as_status(job)
                # Once the worker is no longer active, the durable index is
                # authoritative because file edits/deletes may have updated
                # it after the job completed.
                base = dict(self.code_index.status(workspace_id))
                metadata = self._as_status(job)
                for field_name in ("job_status", "job_id", "started_at", "completed_at", "files_discovered", "files_processed", "files_skipped", "error_count", "index_version", "error"):
                    if field_name in metadata:
                        base[field_name] = metadata[field_name]
                return base
        status = dict(self.code_index.status(workspace_id))
        status.setdefault("job_status", "idle")
        status.setdefault("job_id", None)
        return status

    def cancel(self, workspace_id: str) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = str(root).casefold()
        with self._lock:
            job = self._jobs.get(key)
            if job and job.state in {"queued", "discovering", "indexing"}:
                job.cancel_event.set()
                job.state = "cancelled"
                job.completed_at = _now()
            return self._as_status(job) if job else self.status(workspace_id)

    async def wait_for_quick_completion(self, workspace_id: str, timeout: float = 0.1) -> dict[str, Any]:
        root = self.workspace_service.root_for(workspace_id).resolve()
        key = str(root).casefold()
        with self._lock:
            task = self._jobs.get(key).task if self._jobs.get(key) else None
        if task:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=max(0.0, timeout))
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        return await asyncio.to_thread(self.status, workspace_id)

    async def shutdown(self) -> None:
        self._closed = True
        with self._lock:
            jobs = list(self._jobs.values())
            for job in jobs:
                if job.state in {"queued", "discovering", "indexing"}:
                    job.cancel_event.set()
        tasks = [job.task for job in jobs if job.task and not job.task.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._executor.shutdown(wait=False, cancel_futures=True)

    async def _run(self, key: str, job: _Job) -> None:
        job.started_at = _now()
        job.state = "discovering"
        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(self._executor, self._refresh_in_worker, job)
            with self._lock:
                if job.cancel_event.is_set() or job.state == "cancelled":
                    job.state = "cancelled"
                elif result.get("status") == "partial":
                    job.state = "partial"
                elif result.get("status") in {"ready", "completed"}:
                    job.state = "completed"
                else:
                    job.state = str(result.get("status") or "completed")
                job.files_processed = int(result.get("file_count", job.files_processed) or job.files_processed)
                job.index_version = result.get("indexed_at")
                job.index_snapshot = dict(result)
        except asyncio.CancelledError:
            job.cancel_event.set()
            job.state = "cancelled"
            raise
        except Exception as exc:
            with self._lock:
                job.state = "failed"
                job.error_count += 1
                job.error = str(exc)[:500]
                job.index_snapshot = {"workspace_root": str(self.workspace_service.root_for(job.workspace_id)), "error": job.error}
        finally:
            job.completed_at = _now()

    def _refresh_in_worker(self, job: _Job) -> dict[str, Any]:
        def progress(update: dict[str, Any]) -> None:
            with self._lock:
                job.state = "indexing" if update.get("stage") == "indexing" else "discovering"
                job.files_discovered = int(update.get("files_discovered", job.files_discovered) or job.files_discovered)
                job.files_skipped = int(update.get("files_skipped", job.files_skipped) or job.files_skipped)
                job.files_processed = int(update.get("files_processed", job.files_processed) or job.files_processed)

        refresh = self.code_index.refresh
        parameters = inspect.signature(refresh).parameters
        kwargs: dict[str, Any] = {}
        if "cancel_check" in parameters:
            kwargs.update(
                cancel_check=job.cancel_event.is_set,
                progress_callback=progress,
                max_files=self.max_files,
                max_duration_seconds=self.max_duration_seconds,
                max_total_bytes=self.max_total_bytes,
            )
        return refresh(job.workspace_id, **kwargs)

    @staticmethod
    def _as_status(job: _Job | None) -> dict[str, Any]:
        if job is None:
            return {"status": "not_indexed", "job_status": "idle", "job_id": None}
        status = "indexing" if job.state in {"queued", "discovering", "indexing"} else ("partial" if job.state == "partial" else "ready" if job.state == "completed" else job.state)
        snapshot = dict(job.index_snapshot)
        snapshot.update({
            "status": status,
            "job_status": job.state,
            "job_id": job.job_id,
            "workspace_id": job.workspace_id,
            "started_at": job.started_at,
            "completed_at": job.completed_at,
            "files_discovered": job.files_discovered,
            "files_processed": job.files_processed,
            "files_skipped": job.files_skipped,
            "error_count": job.error_count,
            "index_version": job.index_version,
            "error": job.error,
        })
        return snapshot
