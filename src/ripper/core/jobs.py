"""Background jobs with visible status, progress and cooperative cancellation."""

from __future__ import annotations

import threading
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from ripper.library.db import Database, now
from ripper.net.http import Cancelled as NetCancelled


class Cancelled(Exception):
    pass


class JobContext:
    def __init__(self, runner: JobRunner, job_id: str, cancel: threading.Event) -> None:
        self.id = job_id
        self.warnings: list[str] = []
        self._runner = runner
        self._cancel = cancel
        self._last = -1.0

    def progress(self, fraction: float, message: str = "") -> None:
        """Report progress; raises :class:`Cancelled` if the user asked to stop."""
        if self._cancel.is_set():
            raise Cancelled
        if fraction - self._last >= 0.02 or fraction >= 1:
            self._last = fraction
            self._runner._update(self.id, progress=fraction, message=message)

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def warn(self, message: str) -> None:
        self.warnings.append(message)


class JobRunner:
    def __init__(self, db: Database, on_change: Callable[[], None] = lambda: None) -> None:
        self.db = db
        self.on_change = on_change  # called from worker threads
        self._pools = {
            "": ThreadPoolExecutor(max_workers=2, thread_name_prefix="job"),
            "export": ThreadPoolExecutor(max_workers=1, thread_name_prefix="export"),
        }
        self._cancel: dict[str, threading.Event] = {}
        self._futures: dict[str, Future] = {}
        db.execute(
            "UPDATE tasks SET status='failed', message='Interrupted when the application closed', "
            "finished=? WHERE status IN ('queued', 'running')",
            (now(),),
        )

    def submit(
        self, kind: str, subject: str, work: Callable[[JobContext], str | None], lane: str = ""
    ) -> str:
        """Run ``work``; its return value becomes the completion message.

        Jobs in the "export" lane run one at a time.
        """
        job_id = uuid.uuid4().hex[:12]
        self._cancel[job_id] = threading.Event()
        self.db.execute(
            "INSERT INTO tasks (id, kind, subject, status, started) VALUES (?, ?, ?, 'queued', ?)",
            (job_id, kind, subject, now()),
        )
        self.on_change()
        self._futures[job_id] = self._pools[lane].submit(self._run, job_id, kind, subject, work)
        return job_id

    def _run(self, job_id: str, kind: str, subject: str, work) -> None:
        context = JobContext(self, job_id, self._cancel[job_id])
        detail = ""
        try:
            context.progress(0.0)
            self._update(job_id, status="running")
            message = work(context) or f"{kind} finished"
            status, level = "completed", "info"
            if context.warnings:
                status, level = "completed with warnings", "warning"
                detail = "\n".join(context.warnings)
        except (Cancelled, NetCancelled):
            status, level, message = "cancelled", "info", f"{kind} cancelled"
        except Exception as exc:
            status, level, message = "failed", "error", f"{kind} failed: {exc}"
            detail = traceback.format_exc()
        self.db.log(level, message, subject, detail, job_id)
        self._update(
            job_id,
            status=status,
            message=message,
            detail=detail,
            finished=now(),
            progress=1.0 if status.startswith("completed") else None,
        )

    def _update(self, job_id: str, **values) -> None:
        assignments = ", ".join(f"{name}=?" for name in values)
        self.db.execute(f"UPDATE tasks SET {assignments} WHERE id=?", (*values.values(), job_id))
        self.on_change()

    def cancel(self, job_id: str) -> None:
        if event := self._cancel.get(job_id):
            event.set()

    def tasks(self, limit: int = 100):
        return self.db.execute("SELECT * FROM tasks ORDER BY rowid DESC LIMIT ?", (limit,))

    def is_done(self, job_id: str) -> bool:
        return self._futures[job_id].done()

    @property
    def busy(self) -> bool:
        return any(not f.done() for f in self._futures.values())

    def wait(self, job_id: str, timeout: float = 60) -> None:
        self._futures[job_id].result(timeout)

    def shutdown(self) -> None:
        for event in self._cancel.values():
            event.set()
        for pool in self._pools.values():
            pool.shutdown(wait=True)
