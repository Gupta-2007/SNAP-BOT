import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable

logger = logging.getLogger(__name__)


@dataclass
class QueueJob:
    job_id: str
    label: str
    coro_factory: Callable[[], Awaitable[None]]
    on_cancel: Callable[[], Awaitable[None]] | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    cancelled: bool = False


class QueueManager:
    """Single-worker asyncio.Queue manager (concurrency = 1) safe for 512 MB RAM."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[QueueJob] = asyncio.Queue()
        self._pending: list[QueueJob] = []
        self._active_job: QueueJob | None = None
        self._active_task: asyncio.Task[None] | None = None
        self._active_processes: set[asyncio.subprocess.Process] = set()
        self._worker_task: asyncio.Task[None] | None = None
        self._running = False

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._running = True
            self._worker_task = asyncio.create_task(self._worker_loop(), name="queue-worker")
            logger.info("QueueManager single-worker started.")

    async def stop(self) -> None:
        self._running = False
        await self.cancel_all()
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        logger.info("QueueManager stopped.")

    def enqueue(
        self,
        label: str,
        coro_factory: Callable[[], Awaitable[None]],
        on_cancel: Callable[[], Awaitable[None]] | None = None,
    ) -> tuple[str, int]:
        job_id = uuid.uuid4().hex[:8]
        job = QueueJob(job_id=job_id, label=label, coro_factory=coro_factory, on_cancel=on_cancel)
        self._pending.append(job)
        self._queue.put_nowait(job)
        position = len(self._pending) + (1 if self._active_job else 0)
        return job_id, position

    def register_process(self, proc: asyncio.subprocess.Process) -> None:
        self._active_processes.add(proc)

    def unregister_process(self, proc: asyncio.subprocess.Process) -> None:
        self._active_processes.discard(proc)

    async def _kill_active_processes(self) -> int:
        killed = 0
        for proc in list(self._active_processes):
            if proc.returncode is None:
                try:
                    proc.terminate()
                    killed += 1
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
                except ProcessLookupError:
                    pass
                except Exception as exc:
                    logger.warning("Error killing subprocess: %s", exc)
            self._active_processes.discard(proc)
        return killed

    async def cancel_all(self) -> tuple[bool, int]:
        """Cancel active job + subprocesses and drain pending queue. Returns (had_active, drained_count)."""
        had_active = self._active_job is not None
        if self._active_job:
            self._active_job.cancelled = True

        await self._kill_active_processes()

        if self._active_task and not self._active_task.done():
            self._active_task.cancel()

        drained = 0
        while not self._queue.empty():
            try:
                job = self._queue.get_nowait()
                job.cancelled = True
                if job in self._pending:
                    self._pending.remove(job)
                if job.on_cancel:
                    try:
                        await job.on_cancel()
                    except Exception:
                        pass
                self._queue.task_done()
                drained += 1
            except asyncio.QueueEmpty:
                break

        return had_active, drained

    def get_snapshot(self) -> dict:
        return {
            "active": self._active_job.label if self._active_job else None,
            "active_id": self._active_job.job_id if self._active_job else None,
            "pending": [{"id": j.job_id, "label": j.label} for j in self._pending],
            "queue_size": len(self._pending),
        }

    async def _worker_loop(self) -> None:
        while self._running:
            try:
                job = await self._queue.get()
            except asyncio.CancelledError:
                break

            if job in self._pending:
                self._pending.remove(job)

            if job.cancelled:
                self._queue.task_done()
                continue

            self._active_job = job
            self._active_task = asyncio.create_task(job.coro_factory(), name=f"job-{job.job_id}")
            try:
                await self._active_task
            except asyncio.CancelledError:
                logger.info("Job %s (%s) was cancelled.", job.job_id, job.label)
                if job.on_cancel:
                    try:
                        await job.on_cancel()
                    except Exception:
                        pass
            except Exception as exc:
                logger.exception("Unhandled error in job %s (%s): %s", job.job_id, job.label, exc)
            finally:
                await self._kill_active_processes()
                self._active_task = None
                self._active_job = None
                self._queue.task_done()
