import asyncio
import json
import logging
import os
import time
from collections.abc import AsyncIterator
from typing import Any

import redis
import redis.asyncio as aioredis
from celery import Task
from celery.signals import task_postrun, task_prerun

from csf_downloader.core.logger import ACTIVE_JOB_ID, close_job_logger, subscribe
from csf_downloader.db.db import JobModel, get_db
from csf_downloader.executor.base import STREAM_HEARTBEAT_SECONDS, TERMINAL_STATUSES, BaseJobExecutor
from csf_downloader.executor.interfaces import JobSubmissionResult
from csf_downloader.models import TaskStatus
from csf_downloader.scheduler.scheduler import (
    build_job_signature,
    can_start,
    normalize_conflict_policy,
    resolve_category_policy,
)
from csf_downloader.tasks.celery_app import celery_app
from csf_downloader.web.errors import ApiError
from csf_downloader.web.events import event_broker

logger = logging.getLogger(__name__)

_redis_client: redis.Redis | None = None
_async_redis_client: aioredis.Redis | None = None
_broker_url: str | None = os.getenv("CELERY_BROKER_URL")

if _broker_url:
    try:
        _redis_client = redis.Redis.from_url(
            _broker_url, socket_connect_timeout=5, socket_timeout=10, socket_keepalive=True
        )
        _async_redis_client = aioredis.from_url(_broker_url, socket_connect_timeout=10, socket_timeout=15)
    except Exception as e:
        logger.warning(f"Failed to connect to Redis: {e}")
        _redis_client = None
        _async_redis_client = None


_REDIS_STREAM_MAXLEN = 2000
_REDIS_STREAM_TTL_SECONDS = 7 * 24 * 3600
_EXPIRED_STREAM_KEYS: set[str] = set()


def _stream_key(job_id: str) -> str:
    """Returns the Redis Stream key used to store and read logs for a specific job."""
    return f"job:stream:{job_id}"


def _publish(job_id: str, frame_type: str, **fields: object) -> None:
    """Publishes a JSON-encoded log or status event frame to the job's Redis Stream."""
    if not _redis_client:
        return
    try:
        payload = json.dumps({"type": frame_type, **fields, "ts": time.time()})
        key = _stream_key(job_id)
        _redis_client.xadd(key, {"payload": payload}, maxlen=_REDIS_STREAM_MAXLEN, approximate=True)
        if key not in _EXPIRED_STREAM_KEYS:
            _redis_client.expire(key, _REDIS_STREAM_TTL_SECONDS)
            if len(_EXPIRED_STREAM_KEYS) >= 512:
                _EXPIRED_STREAM_KEYS.clear()
            _EXPIRED_STREAM_KEYS.add(key)
    except Exception as e:
        logger.debug(f"Stream publish failed for {job_id}: {e}")


class CeleryJobExecutor(BaseJobExecutor):
    """Executor implementation that routes task execution to Celery workers via Redis."""

    def __init__(self) -> None:
        super().__init__()
        self._last_reconcile_ts: float = 0.0
        self._pending_signatures: dict[str, str] = {}

    def clear_jobs(self, only_completed: bool = False) -> None:
        """Delete job records from DB/memory after checking no Celery jobs are active when clearing all."""
        if not only_completed:
            with get_db() as db:
                has_active = (
                    db.query(JobModel.id)
                    .filter(JobModel.status.in_([TaskStatus.PENDING.value, TaskStatus.RUNNING.value]))
                    .first()
                    is not None
                )
            if has_active:
                raise ApiError(
                    409,
                    "job_active",
                    (
                        "Cannot clear all jobs while a task is running; "
                        "clear only completed jobs or cancel active jobs first."
                    ),
                )
        super().clear_jobs(only_completed=only_completed)
        if not only_completed:
            self._pending_signatures.clear()
        else:
            for jid in list(self._pending_signatures):
                if self.get_job(jid) is None:
                    self._pending_signatures.pop(jid, None)

    def reconcile_stale_jobs(self, grace_seconds: float = 10.0, now: float | None = None) -> list[str]:
        """Reconcile orphaned DB pending/running jobs that no live Celery worker owns."""
        if _redis_client is None:
            return []
        ts = time.time() if now is None else now
        cutoff = ts - grace_seconds
        with get_db() as db:
            candidates = (
                db.query(JobModel)
                .filter(JobModel.status.in_([TaskStatus.PENDING.value, TaskStatus.RUNNING.value]))
                .filter(JobModel.created_at < cutoff)
                .all()
            )
            candidate_ids = [j.id for j in candidates]
        if not candidate_ids:
            return []

        try:
            inspect = celery_app.control.inspect(timeout=0.75)
            active_map = inspect.active()
        except Exception as e:
            logger.debug(f"Skipping Celery stale-job reconciliation (inspect failed): {e}")
            return []

        if not isinstance(active_map, dict) or not active_map:
            return []

        try:
            reserved_map = inspect.reserved() or {}
            scheduled_map = inspect.scheduled() or {}
        except Exception:
            reserved_map = {}
            scheduled_map = {}

        live_ids: set[str] = set()
        for worker_map in (active_map, reserved_map, scheduled_map):
            if not isinstance(worker_map, dict):
                continue
            for task_list in worker_map.values():
                if not isinstance(task_list, list):
                    continue
                for entry in task_list:
                    if isinstance(entry, dict) and entry.get("id"):
                        live_ids.add(str(entry["id"]))

        orphan_ids = [job_id for job_id in candidate_ids if job_id not in live_ids]
        if not orphan_ids:
            return []

        reconciled: list[str] = []
        with get_db() as db:
            stale_rows = db.query(JobModel).filter(JobModel.id.in_(orphan_ids)).all()
            for job in stale_rows:
                if job.status in (TaskStatus.PENDING.value, TaskStatus.RUNNING.value):
                    job.status = TaskStatus.FAILED.value
                    job.exit_code = -1
                    if job.finished_at is None:
                        job.finished_at = ts
                    if not job.error_message:
                        job.error_message = "Orphaned Celery job absent from active workers."
                    reconciled.append(job.id)
            if reconciled:
                db.commit()

        for job_id in reconciled:
            _publish(job_id, "status", status=TaskStatus.FAILED.value, exit_code=-1)
        if reconciled:
            logger.warning(f"Reconciled {len(reconciled)} orphaned Celery job(s) absent from active workers")
        return reconciled

    def query_jobs(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """List filtered jobs newest-first, running throttled stale-worker reconciliation when needed."""
        now_mono = time.monotonic()
        if _redis_client is not None and now_mono - self._last_reconcile_ts >= 30.0:
            self._last_reconcile_ts = now_mono
            self.reconcile_stale_jobs()
        return super().query_jobs(status=status, category=category, limit=limit, offset=offset)

    def _find_coalescable_job(self, signature: str, *, include_running: bool = False) -> dict[str, Any] | None:
        """Return an existing matching pending (or active when idempotent) job for coalescing."""
        statuses = (
            [TaskStatus.PENDING.value, TaskStatus.RUNNING.value] if include_running else [TaskStatus.PENDING.value]
        )
        for job_id, sig in list(self._pending_signatures.items()):
            if sig != signature:
                continue
            existing = self.get_job(job_id)
            if existing and existing.get("status") in statuses:
                return existing
            if existing is None or existing.get("status") in TERMINAL_STATUSES:
                self._pending_signatures.pop(job_id, None)
        return None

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
        """Checks concurrency limits, creates a pending job record, and dispatches the Celery task."""
        self.loop = asyncio.get_running_loop()
        kwargs = targets or {}

        try:
            normalized_policy = normalize_conflict_policy(conflict_policy)
        except ValueError as e:
            raise ApiError(422, "invalid_conflict_policy", str(e))

        policy = resolve_category_policy(category)
        signature = build_job_signature(category, kwargs, idempotency_key=idempotency_key)
        if idempotency_key and (existing := self._find_coalescable_job(signature, include_running=True)):
            return JobSubmissionResult(job=existing, outcome="coalesced")
        if (
            not idempotency_key
            and policy.queue_mode == "coalesce"
            and normalized_policy != "reject"
            and (existing := self._find_coalescable_job(signature, include_running=False))
        ):
            return JobSubmissionResult(job=existing, outcome="coalesced")

        allowed, conflict_job_id, reason = can_start(job_id, category)
        if not allowed:
            raise ApiError(
                409,
                "job_conflict",
                reason or "A conflicting job is already running.",
                details={
                    "conflict_job_id": conflict_job_id,
                    "category": category,
                    "lock_group": policy.lock_group,
                },
            )

        if category not in celery_app.tasks:
            raise ApiError(400, "unknown_task", f"Task '{category}' not registered in Celery.")

        record = self._create_job_record(
            job_id,
            command,
            category,
            status=TaskStatus.PENDING.value,
            lock_group=policy.lock_group,
        )
        self._pending_signatures[job_id] = signature
        try:
            dispatched = await self._dispatch(job_id, command, category, kwargs)
        except Exception as e:
            self._pending_signatures.pop(job_id, None)
            with get_db() as db:
                if failed_job := db.query(JobModel).filter_by(id=job_id).first():
                    failed_job.status = TaskStatus.FAILED.value
                    failed_job.exit_code = -1
                    failed_job.finished_at = time.time()
                    failed_job.error_message = str(e)
                    db.commit()
            raise
        event_broker.publish(
            "job.queued",
            {
                "job_id": job_id,
                "command": command,
                "category": category,
                "lock_group": policy.lock_group,
                "status": TaskStatus.PENDING.value,
            },
        )
        return JobSubmissionResult(job=dispatched or record, outcome="queued")

    async def cancel_job(self, job_id: str) -> bool:
        """Revokes an active/pending task in Celery and marks it cancelled in DB and Redis."""
        try:
            finished_at = time.time()
            with get_db() as db:
                job = db.query(JobModel).filter_by(id=job_id).first()
                if not job or job.status in TERMINAL_STATUSES:
                    return False
                job.status = TaskStatus.CANCELLED.value
                job.exit_code = -1
                job.finished_at = finished_at
                job.error_message = "Cancelled via API."
                db.commit()
            celery_app.control.revoke(job_id, terminate=True, signal="SIGTERM")
            self._pending_signatures.pop(job_id, None)
            _publish(job_id, "status", status=TaskStatus.CANCELLED.value, exit_code=-1)
            event_broker.publish(
                "job.finished",
                {"job_id": job_id, "status": TaskStatus.CANCELLED.value, "exit_code": -1, "finished_at": finished_at},
            )
            return True
        except Exception as e:
            logger.error(f"Failed to cancel job {job_id}: {e}")
            return False

    async def send_input(self, job_id: str, data: str) -> bool:
        """Not supported for background Celery tasks."""
        return False

    async def stream_output(
        self,
        job_id: str,
        after: str | int | None = None,
        *,
        include_heartbeat: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream buffered and live output from Redis Streams (with disk fallback) for a job."""
        after_str = str(after) if after is not None and after != "" else None
        if not _async_redis_client:
            status = await self.get_status(job_id)
            if status:
                if status.get("status") in TERMINAL_STATUSES:
                    for frame in self._read_persisted_lines(job_id, after_seq=self._parse_after_seq(after_str)):
                        yield frame
                yield {"type": "status", "job_id": job_id, **{k: status[k] for k in ("status", "exit_code")}}
            return

        key = _stream_key(job_id)
        last_id = after_str if (after_str and "-" in after_str) else "0-0"
        has_redis_cursor = last_id != "0-0"
        idle_seconds = 0.0
        seen_telemetry = False

        try:
            while True:
                result = await _async_redis_client.xread({key: last_id}, block=2000, count=50)
                if not result:
                    idle_seconds += 2.0
                    status = await self.get_status(job_id)
                    if status and status["status"] in TERMINAL_STATUSES:
                        stream_exists = has_redis_cursor and bool(await _async_redis_client.exists(key))
                        if not seen_telemetry and (not has_redis_cursor or not stream_exists):
                            for frame in self._read_persisted_lines(job_id, after_seq=self._parse_after_seq(after_str)):
                                yield frame
                        yield {"type": "status", "job_id": job_id, **{k: status[k] for k in ("status", "exit_code")}}
                        return
                    if include_heartbeat and idle_seconds >= STREAM_HEARTBEAT_SECONDS:
                        idle_seconds = 0.0
                        yield {"type": "heartbeat"}
                    continue

                idle_seconds = 0.0
                _, records = result[0]
                for entry_id, fields in records:
                    last_id = entry_id.decode("utf-8") if isinstance(entry_id, bytes) else str(entry_id)
                    frame = self._decode_stream_entry(job_id, fields)
                    if frame.get("type") == "telemetry":
                        frame["cursor"] = last_id
                        seen_telemetry = True
                    if (
                        frame["type"] == "status"
                        and frame.get("status") in TERMINAL_STATUSES
                        and not has_redis_cursor
                        and not seen_telemetry
                    ):
                        for log_frame in self._read_persisted_lines(job_id, after_seq=self._parse_after_seq(after_str)):
                            yield log_frame
                    yield frame
                    if frame["type"] == "status" and frame.get("status") in TERMINAL_STATUSES:
                        return

        except Exception as e:
            logger.error(f"Error streaming logs for job {job_id}: {e}")
            try:
                status = await self.get_status(job_id)
            except Exception as status_err:
                logger.warning(f"Failed to fetch fallback status for job {job_id}: {status_err}")
                return
            if status:
                yield {"type": "status", "job_id": job_id, **{k: status[k] for k in ("status", "exit_code")}}

    def _decode_stream_entry(self, job_id: str, fields: dict[bytes | str, Any]) -> dict[str, Any]:
        """Decodes a raw Redis stream payload into a structured telemetry or status dictionary."""
        raw = fields.get(b"payload") or fields.get("payload")
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        if data.get("type") == "status":
            return {
                "type": "status",
                "job_id": job_id,
                "status": data.get("status"),
                "exit_code": data.get("exit_code"),
            }

        frame: dict[str, Any] = {
            "type": "telemetry",
            "job_id": job_id,
            "source": "log",
            "data": data.get("data", ""),
            "timestamp": data.get("ts", time.time()),
        }
        if data.get("seq") is not None:
            frame["seq"] = data["seq"]
        return frame

    async def _dispatch(
        self, job_id: str, command: str, category: str, kwargs: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Enqueues the specified task into the Celery task queue."""
        if category not in celery_app.tasks:
            raise ApiError(400, "unknown_task", f"Task '{category}' not registered in Celery.")

        celery_app.send_task(category, kwargs=kwargs, task_id=job_id)
        return self.get_job(job_id)


executor = CeleryJobExecutor()


@task_prerun.connect
def on_task_start(sender: Task | None = None, task_id: str | None = None, **kwargs: object) -> None:
    """Celery prerun signal handler that sets active job context and marks status as running in DB and Redis."""
    if not task_id:
        return
    ACTIVE_JOB_ID.set(task_id)
    now = time.time()
    with get_db() as db:
        job = db.query(JobModel).filter_by(id=task_id).first()
        if job:
            job.status = TaskStatus.RUNNING.value
            if job.started_at is None:
                job.started_at = now
            db.commit()

    _publish(task_id, "status", status=TaskStatus.RUNNING.value, exit_code=None)


@task_postrun.connect
def on_task_end(
    sender: Task | None = None, task_id: str | None = None, state: str | None = None, **kwargs: object
) -> None:
    """Celery postrun signal handler that closes logs, persists completion, and publishes status."""
    ACTIVE_JOB_ID.set(None)
    if not task_id:
        return
    executor._pending_signatures.pop(task_id, None)
    if state == "REVOKED":
        status = TaskStatus.CANCELLED.value
        exit_code = -1
    else:
        status = TaskStatus.COMPLETED.value if state == "SUCCESS" else TaskStatus.FAILED.value
        exit_code = 0 if state == "SUCCESS" else 1

    close_job_logger(task_id)

    with get_db() as db:
        job = db.query(JobModel).filter_by(id=task_id).first()
        if job:
            if job.status == TaskStatus.CANCELLED.value:
                status = TaskStatus.CANCELLED.value
                exit_code = -1
            else:
                job.status = status
                job.exit_code = exit_code
                job.finished_at = time.time()
                if status == TaskStatus.FAILED.value and not job.error_message:
                    retval = kwargs.get("retval")
                    if isinstance(retval, BaseException):
                        job.error_message = str(retval) or type(retval).__name__
                db.commit()

    _publish(task_id, "status", status=status, exit_code=exit_code)
    _EXPIRED_STREAM_KEYS.discard(_stream_key(task_id))


def _dispatch_job_log(job_id: str, msg: str, record: logging.LogRecord) -> None:
    """Logger subscriber callback that forwards log messages to active telemetry streams and Redis."""
    frames = executor.dispatch_log_frame(job_id, msg, record)
    if isinstance(frames, list):
        for frame in frames:
            _publish(job_id, "log", data=frame.get("data", ""), seq=frame.get("seq"))
        return
    for line in msg.splitlines() or [""]:
        _publish(job_id, "log", data=line)


subscribe(_dispatch_job_log)
