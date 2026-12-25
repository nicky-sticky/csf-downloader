import asyncio
import collections
import contextlib
import logging
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from csf_downloader.core.logger import JOB_LOG_DIR
from csf_downloader.db.db import JobModel, get_db
from csf_downloader.executor.interfaces import IJobExecutor
from csf_downloader.models import TaskStatus

logger = logging.getLogger(__name__)

TERMINAL_STATUSES: set[str] = {
    TaskStatus.COMPLETED.value,
    TaskStatus.FAILED.value,
    TaskStatus.CANCELLED.value,
}
TELEMETRY_BUFFER_MAX = 5000
PERSISTED_LOG_REPLAY_MAX = 2000
STREAM_HEARTBEAT_SECONDS = 15.0


def read_log_tail(log_file: Path, limit: int = PERSISTED_LOG_REPLAY_MAX) -> tuple[list[str], int]:
    """Stream a log file in O(limit) memory, returning (tail_lines, start_seq_index)."""
    if limit <= 0 or not log_file.exists():
        return [], 0
    tail: collections.deque[str] = collections.deque(maxlen=limit)
    total = 0
    with log_file.open("r", encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            tail.append(raw_line.rstrip("\r\n"))
            total += 1
    lines = list(tail)
    start_idx = max(0, total - len(lines))
    return lines, start_idx


class BaseJobExecutor(IJobExecutor):
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.RLock()
        self.active_output_queues: dict[str, list[asyncio.Queue[dict[str, Any]]]] = {}
        self.telemetry_buffers: dict[str, collections.deque[dict[str, Any]]] = {}
        self.line_counters: dict[str, int] = {}

    async def get_status(self, job_id: str) -> dict[str, Any] | None:
        """Return job metadata asynchronously via a worker thread."""
        return await asyncio.to_thread(self.get_job, job_id)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with get_db() as db:
            job = db.query(JobModel).filter(JobModel.id == job_id).first()
            if job:
                return self._job_to_dict(job)
        return None

    def query_jobs(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return paginated job records ordered newest-first alongside the total matching count."""
        safe_limit = max(1, min(limit, 500))
        safe_offset = max(0, offset)
        with get_db() as db:
            query = db.query(JobModel)
            if status:
                query = query.filter(JobModel.status == status)
            if category:
                query = query.filter(JobModel.category == category)
            total = query.count()
            rows = query.order_by(JobModel.created_at.desc()).offset(safe_offset).limit(safe_limit).all()
            return [self._job_to_dict(row) for row in rows], int(total)

    def reconcile_stale_jobs(self) -> list[str]:
        """Reconcile orphaned jobs on startup or poll."""
        return []

    def _delete_job_log_files(self, job_ids: list[str]) -> None:
        """Delete persisted per-job log files for removed job IDs, ignoring missing files."""
        for job_id in job_ids:
            with contextlib.suppress(OSError):
                (JOB_LOG_DIR / f"{job_id}.log").unlink(missing_ok=True)

    def _clear_job_memory_locked(self, job_id: str) -> None:
        """Remove in-memory buffers and line counters for job_id (caller holds self._lock)."""
        self.telemetry_buffers.pop(job_id, None)
        self.line_counters.pop(job_id, None)

    def _prune_old_buffers_locked(self, max_cached: int = 20) -> None:
        """Trim cached in-memory telemetry buffers above max_cached (caller holds self._lock)."""
        while len(self.telemetry_buffers) > max_cached:
            oldest_id = next(iter(self.telemetry_buffers))
            self._clear_job_memory_locked(oldest_id)

    def clear_jobs(self, only_completed: bool = False) -> None:
        deleted_ids: list[str] = []
        with get_db() as db:
            if only_completed:
                query = db.query(JobModel).filter(JobModel.status.in_(list(TERMINAL_STATUSES)))
                deleted_ids = [
                    row[0] for row in db.query(JobModel.id).filter(JobModel.status.in_(list(TERMINAL_STATUSES))).all()
                ]
                query.delete(synchronize_session=False)
            else:
                deleted_ids = [row.id for row in db.query(JobModel.id).all()]
                db.query(JobModel).delete(synchronize_session=False)
            db.commit()

        with self._lock:
            if not only_completed:
                self.telemetry_buffers.clear()
                self.line_counters.clear()
            else:
                for job_id in deleted_ids:
                    self._clear_job_memory_locked(job_id)

        self._delete_job_log_files(deleted_ids)
        logger.info("Job history cleared")

    def delete_job(self, job_id: str) -> str:
        """Delete a single terminal job record and its persisted log file."""
        with get_db() as db:
            job = db.query(JobModel).filter(JobModel.id == job_id).first()
            if not job:
                return "not_found"
            if job.status not in TERMINAL_STATUSES:
                return "active"
            db.delete(job)
            db.commit()

        with self._lock:
            self._clear_job_memory_locked(job_id)
        self._delete_job_log_files([job_id])
        return "deleted"

    @staticmethod
    def _parse_after_seq(after: str | int | None) -> int:
        """Parse an optional cursor into a 0-based line sequence offset (-1 for start)."""
        if after is None or after == "":
            return -1
        try:
            return int(after)
        except (TypeError, ValueError):
            return -1

    def _read_persisted_lines(
        self, job_id: str, after_seq: int = -1, max_lines: int = PERSISTED_LOG_REPLAY_MAX
    ) -> list[dict[str, Any]]:
        """Read persisted log lines from disk with monotonic sequence numbers in O(max_lines) memory."""
        log_file = JOB_LOG_DIR / f"{job_id}.log"
        if not log_file.exists() or max_lines <= 0:
            return []
        try:
            now = time.time()
            if after_seq < 0:
                lines, start_idx = read_log_tail(log_file, limit=max_lines)
                return [
                    {
                        "type": "telemetry",
                        "job_id": job_id,
                        "source": "log",
                        "data": line,
                        "seq": idx,
                        "cursor": str(idx),
                        "timestamp": now,
                    }
                    for idx, line in enumerate(lines, start=start_idx)
                ]

            window: collections.deque[tuple[int, str]] = collections.deque(maxlen=max_lines)
            with log_file.open("r", encoding="utf-8", errors="replace") as f:
                for idx, raw_line in enumerate(f):
                    if idx > after_seq:
                        window.append((idx, raw_line.rstrip("\r\n")))
        except Exception:
            return []

        return [
            {
                "type": "telemetry",
                "job_id": job_id,
                "source": "log",
                "data": line,
                "seq": idx,
                "cursor": str(idx),
                "timestamp": now,
            }
            for idx, line in window
        ]

    def _broadcast_frames(self, job_id: str, frames: list[dict[str, Any]], *, clear_queues: bool = False) -> None:
        """Deliver frames to all active output queues registered for job_id."""
        if not frames and not clear_queues:
            return
        with self._lock:
            queues = (
                list(self.active_output_queues.pop(job_id, ()))
                if clear_queues
                else list(self.active_output_queues.get(job_id, ()))
            )
            loop = self.loop
        if not queues:
            return
        if not (loop and loop.is_running()):
            try:
                loop = asyncio.get_running_loop()
                self.loop = loop
            except RuntimeError:
                loop = None
        if loop and loop.is_running():
            for q in queues:
                for frame in frames:
                    loop.call_soon_threadsafe(q.put_nowait, frame)

    def _has_cached_replay_covering_locked(self, job_id: str, after_seq: int) -> bool:
        """Return True when in-memory telemetry buffer covers everything after after_seq while _lock is held."""
        cached_frames = self.telemetry_buffers.get(job_id)
        if not cached_frames:
            return False
        earliest_seq = int(cached_frames[0].get("seq", 0))
        return earliest_seq <= after_seq + 1

    def _read_stream_init_offloop(
        self, job_id: str, after_seq: int
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Load job DB status and fallback disk lines on a worker thread without holding _lock."""
        status = self.get_job(job_id)
        with self._lock:
            has_cached = self._has_cached_replay_covering_locked(job_id, after_seq)
        disk_frames = [] if has_cached else self._read_persisted_lines(job_id, after_seq=after_seq)
        return status, disk_frames

    async def stream_output(
        self,
        job_id: str,
        after: str | int | None = None,
        *,
        include_heartbeat: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream telemetry frames for a job without blocking the event loop under _lock."""
        if not (self.loop and self.loop.is_running()):
            self.loop = asyncio.get_running_loop()
        after_seq = self._parse_after_seq(after)
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        status, disk_frames = await asyncio.to_thread(self._read_stream_init_offloop, job_id, after_seq)

        with self._lock:
            cached_frames = list(self.telemetry_buffers.get(job_id, ()))
            if cached_frames and self._has_cached_replay_covering_locked(job_id, after_seq):
                replay_frames = [frame for frame in cached_frames if int(frame.get("seq", -1)) > after_seq]
            elif disk_frames:
                replay_frames = disk_frames
            else:
                replay_frames = [frame for frame in cached_frames if int(frame.get("seq", -1)) > after_seq]

            if status is None or status.get("status") in TERMINAL_STATUSES:
                is_terminal = True
            else:
                self.active_output_queues.setdefault(job_id, []).append(q)
                is_terminal = False

        if status is None:
            return

        if is_terminal:
            for frame in replay_frames:
                yield frame
            yield {"type": "status", "job_id": job_id, **{k: status[k] for k in ("status", "exit_code")}}
            return

        # Replay any early buffered/persisted frames emitted before the client joined
        last_replayed_seq = after_seq
        for frame in replay_frames:
            last_replayed_seq = max(last_replayed_seq, int(frame.get("seq", -1)))
            yield frame

        try:
            while True:
                try:
                    frame = await asyncio.wait_for(q.get(), timeout=STREAM_HEARTBEAT_SECONDS)
                except TimeoutError:
                    latest = await asyncio.to_thread(self.get_job, job_id)
                    if latest is None:
                        break
                    if latest.get("status") in TERMINAL_STATUSES:
                        yield {
                            "type": "status",
                            "job_id": job_id,
                            **{k: latest[k] for k in ("status", "exit_code")},
                        }
                        break
                    if include_heartbeat:
                        yield {"type": "heartbeat"}
                    continue

                if frame.get("type") == "telemetry":
                    frame_seq = int(frame.get("seq", -1))
                    if frame_seq <= last_replayed_seq:
                        continue
                    last_replayed_seq = frame_seq
                yield frame
                if frame.get("type") == "status" and frame.get("status") in TERMINAL_STATUSES:
                    break
        finally:
            with self._lock:
                queues = self.active_output_queues.get(job_id)
                if queues and q in queues:
                    queues.remove(q)

    def dispatch_log_frame(self, job_id: str, msg: str, record: logging.LogRecord) -> list[dict[str, Any]]:
        """Dispatch a telemetry log frame to the job's active output queues and telemetry buffer."""
        lines = msg.splitlines() or [""]
        frames: list[dict[str, Any]] = []
        with self._lock:
            buffer = self.telemetry_buffers.setdefault(job_id, collections.deque(maxlen=TELEMETRY_BUFFER_MAX))
            for line in lines:
                seq = self.line_counters.get(job_id, 0)
                self.line_counters[job_id] = seq + 1
                frame = {
                    "type": "telemetry",
                    "job_id": job_id,
                    "source": "log",
                    "data": line,
                    "seq": seq,
                    "cursor": str(seq),
                    "timestamp": record.created,
                }
                buffer.append(frame)
                frames.append(frame)
            self._prune_old_buffers_locked()

        self._broadcast_frames(job_id, frames)
        return frames

    # -- HELPER METHODS --

    def _job_to_dict(self, job: JobModel) -> dict[str, Any]:
        """Convert a JobModel row to its API response dict."""
        return {
            "id": job.id,
            "command": job.command,
            "category": job.category,
            "lock_group": job.lock_group,
            "status": job.status,
            "exit_code": job.exit_code,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "error": job.error_message,
        }

    def _create_job_record(
        self,
        job_id: str,
        command: str,
        category: str,
        status: str = TaskStatus.PENDING.value,
        *,
        lock_group: str | None = None,
        started_at: float | None = None,
    ) -> dict[str, Any]:
        """Persist and return a newly created job record in the database."""
        now = time.time()
        effective_started_at = (
            started_at if started_at is not None else (now if status == TaskStatus.RUNNING.value else None)
        )
        row = JobModel(
            id=job_id,
            command=command,
            category=category,
            lock_group=lock_group,
            status=status,
            created_at=now,
            started_at=effective_started_at,
        )
        with get_db() as db:
            db.add(row)
            db.commit()
            return self._job_to_dict(row)
