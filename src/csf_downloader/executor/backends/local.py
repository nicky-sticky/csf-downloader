import asyncio
import collections
import contextlib
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from csf_downloader.core import config
from csf_downloader.core.logger import ACTIVE_JOB_ID, close_job_logger, subscribe
from csf_downloader.db.db import JobModel, get_db, reconcile_stale_local_jobs
from csf_downloader.executor.base import TERMINAL_STATUSES, BaseJobExecutor
from csf_downloader.executor.interfaces import JobSubmissionResult
from csf_downloader.models import TaskStatus
from csf_downloader.scheduler.scheduler import (
    QueuedJobSnapshot,
    build_job_signature,
    evaluate_submission,
    normalize_conflict_policy,
)
from csf_downloader.tasks.operations import TASK_REGISTRY
from csf_downloader.web.errors import ApiError
from csf_downloader.web.events import event_broker

logger = logging.getLogger(__name__)

# Single-worker pool
thread_executor: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local_job_worker")


@dataclass(frozen=True)
class _QueuedLocalTask:
    """In-memory pending execution payload waiting for the local worker slot."""

    job_id: str
    command: str
    category: str
    lock_group: str | None
    targets: dict[str, Any] | None
    signature: str


class LocalJobExecutor(BaseJobExecutor):
    """Executor implementation running jobs in a single worker thread with category FIFO queueing."""

    def __init__(self) -> None:
        super().__init__()
        self._submit_lock: asyncio.Lock = asyncio.Lock()
        self._active_task: asyncio.Task[None] | None = None
        self._active_job_id: str | None = None
        self._active_category: str | None = None
        self._active_signature: str | None = None
        self._pending_queue: collections.deque[_QueuedLocalTask] = collections.deque()
        self._started: asyncio.Event | None = None
        self._cancel_event: threading.Event | None = None
        self._worker_busy: bool = False

    def clear_jobs(self, only_completed: bool = False) -> None:
        """Delete job records from DB/memory and drop queued tasks when clearing all history."""
        if not only_completed and (
            self._worker_busy or (self._active_task is not None and not self._active_task.done())
        ):
            raise ApiError(
                409,
                "job_active",
                "Cannot clear all jobs while a task is running; clear only completed jobs or cancel active jobs first.",
            )
        if not only_completed:
            self._pending_queue.clear()
        super().clear_jobs(only_completed=only_completed)

    def reconcile_stale_jobs(self) -> list[str]:
        """Reconcile interrupted pending/running local jobs in the database."""
        return reconcile_stale_local_jobs()

    def _active_snapshots(self) -> list[QueuedJobSnapshot]:
        """Build active job snapshot list for scheduler policy checks."""
        if self._worker_busy or (self._active_task is not None and not self._active_task.done()):
            return [
                QueuedJobSnapshot(
                    id=self._active_job_id or "active",
                    category=self._active_category or "default",
                    signature=self._active_signature,
                )
            ]
        return []

    def _pending_snapshots(self) -> list[QueuedJobSnapshot]:
        """Build ordered pending job snapshots from the in-memory queue."""
        return [
            QueuedJobSnapshot(id=item.job_id, category=item.category, signature=item.signature)
            for item in self._pending_queue
        ]

    async def submit_job(
        self,
        job_id: str,
        command: str,
        category: str,
        targets: dict[str, Any] | None = None,
        *,
        conflict_policy: str | None = None,
        idempotency_key: str | None = None,
    ) -> JobSubmissionResult:
        """Validate, schedule (start / FIFO queue / coalesce / 409 reject), and dispatch a local task."""
        self.loop = asyncio.get_running_loop()
        if category not in TASK_REGISTRY:
            raise ApiError(400, "unknown_task", f"Task '{category}' not registered locally.")

        try:
            normalized_policy = normalize_conflict_policy(conflict_policy)
        except ValueError as e:
            raise ApiError(422, "invalid_conflict_policy", str(e))

        signature = build_job_signature(category, targets, idempotency_key=idempotency_key)

        async with self._submit_lock:
            decision = evaluate_submission(
                category,
                self._active_snapshots(),
                self._pending_snapshots(),
                max_concurrent_jobs=1,
                pending_queue_max=config.settings.pending_queue_max,
                conflict_policy=normalized_policy,
                signature=signature,
                idempotency_key=idempotency_key,
            )

            if decision.action == "coalesce" and decision.existing_job_id:
                existing = self.get_job(decision.existing_job_id)
                if existing is not None:
                    return JobSubmissionResult(job=existing, outcome="coalesced")
                raise ApiError(
                    409,
                    "job_conflict",
                    decision.reason or "A conflicting job is already running.",
                    details={"conflict_job_id": decision.existing_job_id, "category": category},
                )

            if decision.action == "reject":
                raise ApiError(
                    409,
                    "job_conflict",
                    decision.reason or "A conflicting job is already running.",
                    details={
                        "conflict_job_id": decision.conflict_job_id,
                        "category": category,
                        "lock_group": decision.lock_group,
                    },
                )

            if decision.action == "queue":
                record = self._create_job_record(
                    job_id,
                    command,
                    category,
                    status=TaskStatus.PENDING.value,
                    lock_group=decision.lock_group,
                )
                self._pending_queue.append(
                    _QueuedLocalTask(
                        job_id=job_id,
                        command=command,
                        category=category,
                        lock_group=decision.lock_group,
                        targets=targets,
                        signature=signature,
                    )
                )
                event_broker.publish(
                    "job.queued",
                    {
                        "job_id": job_id,
                        "command": command,
                        "category": category,
                        "lock_group": decision.lock_group,
                        "status": TaskStatus.PENDING.value,
                        "queue_position": len(self._pending_queue),
                    },
                )
                return JobSubmissionResult(job=record, outcome="queued")

            now = time.time()
            created = self._create_job_record(
                job_id,
                command,
                category,
                status=TaskStatus.RUNNING.value,
                lock_group=decision.lock_group,
                started_at=now,
            )
            record = await self._dispatch(
                job_id, command, category, targets, signature=signature, lock_group=decision.lock_group
            )
            return JobSubmissionResult(job=record or created, outcome="started")

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a pending queued job or currently running local task, or reconcile a stale DB record."""
        async with self._submit_lock:
            queued_match = next((item for item in self._pending_queue if item.job_id == job_id), None)
            if queued_match is not None:
                self._pending_queue.remove(queued_match)
                finished_at = time.time()
                with get_db() as db:
                    job = db.query(JobModel).filter(JobModel.id == job_id).first()
                    if job and job.status not in TERMINAL_STATUSES:
                        job.status = TaskStatus.CANCELLED.value
                        job.exit_code = -1
                        job.finished_at = finished_at
                        job.error_message = "Cancelled while waiting in queue."
                        db.commit()
                cancel_frame = {
                    "type": "status",
                    "job_id": job_id,
                    "status": TaskStatus.CANCELLED.value,
                    "exit_code": -1,
                    "finished_at": finished_at,
                }
                self._broadcast_frames(job_id, [cancel_frame], clear_queues=True)
                event_broker.publish(
                    "job.finished",
                    {
                        "job_id": job_id,
                        "command": queued_match.command,
                        "category": queued_match.category,
                        "status": TaskStatus.CANCELLED.value,
                        "exit_code": -1,
                        "finished_at": finished_at,
                        "error": "Cancelled while waiting in queue.",
                    },
                )
                return True

        task = self._active_task
        if task is None or self._active_job_id != job_id:
            if task is None:
                finished_at = time.time()
                with get_db() as db:
                    job = db.query(JobModel).filter(JobModel.id == job_id).first()
                    if job and job.status not in TERMINAL_STATUSES:
                        job.status = TaskStatus.CANCELLED.value
                        job.exit_code = -1
                        job.finished_at = finished_at
                        job.error_message = "Stale job marked cancelled."
                        db.commit()
                        cancel_frame = {
                            "type": "status",
                            "job_id": job_id,
                            "status": TaskStatus.CANCELLED.value,
                            "exit_code": -1,
                            "finished_at": finished_at,
                        }
                        self._broadcast_frames(job_id, [cancel_frame], clear_queues=True)
                        event_broker.publish(
                            "job.finished",
                            {
                                "job_id": job_id,
                                "command": job.command,
                                "category": job.category,
                                "status": TaskStatus.CANCELLED.value,
                                "exit_code": -1,
                                "finished_at": finished_at,
                                "error": "Stale job marked cancelled.",
                            },
                        )
                        return True
            return False

        # Wait for the task to actually start inside run_callable before cancelling.
        started = self._started
        if started is None:
            return False
        await started.wait()

        task = self._active_task
        if task is None or self._active_job_id != job_id:
            return False
        if self._cancel_event is not None:
            self._cancel_event.set()
        task.cancel()
        return True

    async def send_input(self, job_id: str, data: str) -> bool:
        """Not supported for local tasks."""
        return False

    async def _dispatch(
        self,
        job_id: str,
        command: str,
        category: str,
        targets: dict[str, Any] | None,
        *,
        signature: str | None = None,
        lock_group: str | None = None,
    ) -> dict[str, Any] | None:
        """Spawns the task function inside a background worker thread."""
        if category not in TASK_REGISTRY:
            raise ApiError(400, "unknown_task", f"Task '{category}' not registered locally.")

        task_func: Callable[..., Any] = TASK_REGISTRY[category]
        kwargs = targets or {}

        self._started = asyncio.Event()
        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        self._worker_busy = True
        self._active_category = category
        self._active_signature = signature
        started_at = time.time()

        async def run_callable() -> None:
            exit_code: int | str = -1
            error_message: str | None = None
            executor_dispatched = False
            worker_state_lock = threading.Lock()
            worker_state: dict[str, str] = {"status": "pending"}
            worker_done_async = asyncio.Event()
            try:
                captured_error: list[str | None] = [None]
                loop = asyncio.get_running_loop()

                def run_with_context() -> int:
                    token = ACTIVE_JOB_ID.set(job_id)
                    with worker_state_lock:
                        if worker_state["status"] == "aborted" or cancel_event.is_set():
                            worker_state["status"] = "aborted"
                            ACTIVE_JOB_ID.reset(token)
                            with contextlib.suppress(RuntimeError):
                                loop.call_soon_threadsafe(worker_done_async.set)
                            return -1
                        worker_state["status"] = "running"

                    try:
                        res = task_func(**kwargs)
                        if isinstance(res, int) and not isinstance(res, bool):
                            return res
                        return 0
                    except Exception as e:
                        logger.error(f"Error in job {job_id}: {e}", exc_info=True)
                        captured_error[0] = str(e)
                        return -1
                    finally:
                        ACTIVE_JOB_ID.reset(token)
                        with worker_state_lock:
                            worker_state["status"] = "finished"
                        self._worker_busy = False
                        with contextlib.suppress(RuntimeError):
                            loop.call_soon_threadsafe(worker_done_async.set)

                self._started.set()
                executor_dispatched = True
                exit_code = await loop.run_in_executor(thread_executor, run_with_context)
                error_message = captured_error[0]
                if cancel_event.is_set():
                    exit_code = TaskStatus.CANCELLED
                    error_message = error_message or "Job cancelled."
            except asyncio.CancelledError:
                cancel_event.set()
                exit_code = TaskStatus.CANCELLED
                error_message = "Job cancelled."
                with worker_state_lock:
                    if worker_state["status"] == "pending":
                        worker_state["status"] = "aborted"
                        with contextlib.suppress(RuntimeError):
                            loop.call_soon_threadsafe(worker_done_async.set)
                raise
            except Exception as e:
                logger.error(f"Job {job_id} run failed: {e}", exc_info=True)
                error_message = str(e)
            finally:
                if not executor_dispatched:
                    self._worker_busy = False
                    worker_done_async.set()
                finalize_task = asyncio.ensure_future(
                    self._finalize_job(
                        job_id,
                        exit_code,
                        error_message=error_message,
                        worker_done_async=worker_done_async,
                    )
                )
                while not finalize_task.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.shield(finalize_task)

        task = asyncio.create_task(run_callable())
        self._active_task = task
        self._active_job_id = job_id

        event_broker.publish(
            "job.started",
            {
                "job_id": job_id,
                "command": command,
                "category": category,
                "lock_group": lock_group,
                "status": TaskStatus.RUNNING.value,
                "started_at": started_at,
            },
        )

        def cleanup_task(t: asyncio.Task[None]) -> None:
            if self._active_task is t:
                self._active_task = None
                self._active_job_id = None
                self._active_category = None
                self._active_signature = None
                self._cancel_event = None

        task.add_done_callback(cleanup_task)
        return self.get_job(job_id)

    async def _dispatch_next_queued(
        self,
        finishing_job_id: str,
        *,
        worker_done_async: asyncio.Event | None = None,
    ) -> None:
        """Atomically release the finished slot and dispatch the next FIFO pending job."""
        if worker_done_async is not None and not worker_done_async.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(asyncio.ensure_future(worker_done_async.wait()))

        async with self._submit_lock:
            if self._active_job_id == finishing_job_id:
                self._active_task = None
                self._active_job_id = None
                self._active_category = None
                self._active_signature = None
                self._cancel_event = None
            if worker_done_async is None or worker_done_async.is_set():
                self._worker_busy = False

            while self._pending_queue:
                next_item = self._pending_queue.popleft()
                try:
                    now = time.time()
                    with get_db() as db:
                        if job := db.query(JobModel).filter(JobModel.id == next_item.job_id).first():
                            job.status = TaskStatus.RUNNING.value
                            job.started_at = now
                            db.commit()
                    await self._dispatch(
                        next_item.job_id,
                        next_item.command,
                        next_item.category,
                        next_item.targets,
                        signature=next_item.signature,
                        lock_group=next_item.lock_group,
                    )
                    return
                except Exception as e:
                    if isinstance(e, RuntimeError) and "no running event loop" in str(e).lower():
                        return
                    logger.error(f"Failed dispatching queued job {next_item.job_id}: {e}", exc_info=True)
                    failed_at = time.time()
                    with get_db() as db:
                        if job := db.query(JobModel).filter(JobModel.id == next_item.job_id).first():
                            job.status = TaskStatus.FAILED.value
                            job.exit_code = -1
                            job.finished_at = failed_at
                            job.error_message = str(e)
                            db.commit()
                    self._broadcast_frames(
                        next_item.job_id,
                        [
                            {
                                "type": "status",
                                "job_id": next_item.job_id,
                                "status": TaskStatus.FAILED.value,
                                "exit_code": -1,
                                "finished_at": failed_at,
                                "error": str(e),
                            }
                        ],
                        clear_queues=True,
                    )
                    event_broker.publish(
                        "job.finished",
                        {
                            "job_id": next_item.job_id,
                            "command": next_item.command,
                            "category": next_item.category,
                            "status": TaskStatus.FAILED.value,
                            "exit_code": -1,
                            "finished_at": failed_at,
                            "error": str(e),
                        },
                    )

    async def _finalize_job(
        self,
        job_id: str,
        exit_code: int | str,
        *,
        error_message: str | None = None,
        worker_done_async: asyncio.Event | None = None,
    ) -> None:
        """Updates job status to completed/failed, notifies listeners, closes logger, and drains queue."""
        if exit_code == TaskStatus.CANCELLED:
            status = TaskStatus.CANCELLED.value
            code = -1
        else:
            code = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else -1
            status = TaskStatus.COMPLETED.value if code == 0 else TaskStatus.FAILED.value

        # Close and flush job log handler before persisting completion so disk log reads are complete
        close_job_logger(job_id)

        finished_at = time.time()
        job_category = ""
        job_command = ""
        with get_db() as db:
            job = db.query(JobModel).filter(JobModel.id == job_id).first()
            if job:
                job.status = status
                job.exit_code = code
                job.finished_at = finished_at
                if error_message is not None:
                    job.error_message = error_message
                job_category = job.category
                job_command = job.command
                db.commit()

        with self._lock:
            self._prune_old_buffers_locked()

        frame = {
            "type": "status",
            "job_id": job_id,
            "status": status,
            "exit_code": code,
            "finished_at": finished_at,
            "error": error_message,
        }
        self._broadcast_frames(job_id, [frame], clear_queues=True)
        event_broker.publish(
            "job.finished",
            {
                "job_id": job_id,
                "command": job_command,
                "category": job_category,
                "status": status,
                "exit_code": code,
                "finished_at": finished_at,
                "error": error_message,
            },
        )

        await self._dispatch_next_queued(job_id, worker_done_async=worker_done_async)


executor = LocalJobExecutor()


def _dispatch_job_log(job_id: str, msg: str, record: logging.LogRecord) -> None:
    """Subscribed logging handler callback to dispatch logs to active telemetry streams."""
    executor.dispatch_log_frame(job_id, msg, record)


subscribe(_dispatch_job_log)
