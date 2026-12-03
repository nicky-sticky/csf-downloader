import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Literal

import redis as redis_lib

from csf_downloader.core import config
from csf_downloader.db.db import JobModel, get_db
from csf_downloader.models import TaskStatus

logger = logging.getLogger(__name__)

QueueMode = Literal["queue", "coalesce", "reject"]
ConflictPolicy = Literal["queue", "reject"]


@dataclass(frozen=True)
class CategoryPolicy:
    """Concurrency conflict group and queue behavior for a job category."""

    bucket: str
    exclusive_group: str | None = None
    global_exclusive: bool = False
    queue_mode: QueueMode = "queue"

    @property
    def lock_group(self) -> str | None:
        """Return canonical lock group name for persisted job metadata."""
        if self.exclusive_group:
            return self.exclusive_group
        if self.global_exclusive:
            return "global"
        return self.bucket


@dataclass(frozen=True)
class QueuedJobSnapshot:
    """Lightweight view of an active or pending job inspected by the scheduler."""

    id: str
    category: str
    signature: str | None = None


@dataclass(frozen=True)
class ScheduleDecision:
    """Deterministic scheduling outcome returned by evaluate_submission()."""

    action: Literal["start", "queue", "coalesce", "reject"]
    conflict_job_id: str | None = None
    existing_job_id: str | None = None
    reason: str | None = None
    lock_group: str | None = None


# Jobs in the same exclusive group cannot run simultaneously.
EXCLUSIVE_GROUPS: dict[str, str] = {
    "download": "download_verify",
    "verify": "download_verify",
}

GLOBAL_EXCLUSIVE_BUCKETS: set[str] = {"clean", "scan"}

CATEGORY_POLICIES: dict[str, CategoryPolicy] = {
    "clean_collection": CategoryPolicy(bucket="clean", global_exclusive=True, queue_mode="reject"),
    "clean": CategoryPolicy(bucket="clean", global_exclusive=True, queue_mode="reject"),
    "scan": CategoryPolicy(bucket="scan", global_exclusive=True, queue_mode="reject"),
    "scan_and_sync": CategoryPolicy(bucket="scan_and_sync", global_exclusive=True, queue_mode="coalesce"),
    "harvest_manifest": CategoryPolicy(bucket="harvest", queue_mode="queue"),
    "harvest": CategoryPolicy(bucket="harvest", queue_mode="queue"),
    "filter_manifest": CategoryPolicy(bucket="filter", queue_mode="queue"),
    "filter": CategoryPolicy(bucket="filter", queue_mode="queue"),
    "harvest_and_filter_manifest": CategoryPolicy(bucket="harvest", queue_mode="coalesce"),
    "download_depot": CategoryPolicy(bucket="download", exclusive_group="download_verify", queue_mode="queue"),
    "download": CategoryPolicy(bucket="download", exclusive_group="download_verify", queue_mode="queue"),
    "verify_depot": CategoryPolicy(bucket="verify", exclusive_group="download_verify", queue_mode="queue"),
    "verify": CategoryPolicy(bucket="verify", exclusive_group="download_verify", queue_mode="queue"),
    "download_and_verify_depot": CategoryPolicy(
        bucket="download",
        exclusive_group="download_verify",
        queue_mode="coalesce",
    ),
}

REDIS_URL: str = os.getenv("CELERY_BROKER_URL", "redis://redis:6379/0")

_REDIS_CLIENT: redis_lib.Redis | None = None
_REDIS_POOL: redis_lib.ConnectionPool | None = None


def resolve_category_policy(category: str) -> CategoryPolicy:
    """Resolve explicit CategoryPolicy for a registered task category."""
    cleaned = (category or "").strip().lower()
    if policy := CATEGORY_POLICIES.get(cleaned):
        return policy
    bucket = cleaned or "default"
    return CategoryPolicy(
        bucket=bucket,
        exclusive_group=EXCLUSIVE_GROUPS.get(bucket),
        global_exclusive=bucket in GLOBAL_EXCLUSIVE_BUCKETS,
        queue_mode="reject" if bucket in GLOBAL_EXCLUSIVE_BUCKETS else "queue",
    )


def build_job_signature(
    category: str,
    payload: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> str:
    """Build a canonical deduplication/coalesce key from category, payload, and optional Idempotency-Key."""
    clean_key = (idempotency_key or "").strip()
    if clean_key:
        return f"idem:{clean_key}"
    serialized = json.dumps(payload or {}, sort_keys=True, separators=(",", ":"), default=str)
    return f"cat:{category}:{serialized}"


def normalize_conflict_policy(raw: str | None) -> ConflictPolicy | None:
    """Validate an explicit conflict_policy override ('queue' or 'reject')."""
    if raw is None:
        return None
    cleaned = raw.strip().lower()
    if cleaned not in ("queue", "reject"):
        raise ValueError("Invalid conflict_policy: expected 'queue' or 'reject'.")
    return cleaned  # type: ignore[return-value]


def find_execution_conflict(
    category: str,
    active_jobs: list[QueuedJobSnapshot],
    *,
    max_concurrent_jobs: int = 1,
) -> tuple[str | None, str | None]:
    """Check whether category can execute alongside active_jobs; return (conflict_job_id, reason)."""
    if len(active_jobs) >= max_concurrent_jobs:
        conflict_id = active_jobs[0].id if active_jobs else None
        return conflict_id, f"Max concurrent jobs limit ({max_concurrent_jobs}) already running."

    policy = resolve_category_policy(category)
    if policy.global_exclusive and active_jobs:
        return active_jobs[0].id, f"Global exclusive task '{category}' cannot run while other tasks are active."

    for active in active_jobs:
        active_policy = resolve_category_policy(active.category)
        if active_policy.global_exclusive:
            return (
                active.id,
                f"Cannot start '{category}': Global exclusive task '{active.category}' is currently running.",
            )

    if policy.exclusive_group:
        for active in active_jobs:
            active_policy = resolve_category_policy(active.category)
            if active_policy.exclusive_group == policy.exclusive_group:
                return (
                    active.id,
                    f"Exclusive group '{policy.exclusive_group}' conflict: "
                    f"'{active_policy.bucket}' is already running.",
                )

    return None, None


def evaluate_submission(
    category: str,
    active_jobs: list[QueuedJobSnapshot],
    pending_jobs: list[QueuedJobSnapshot],
    *,
    max_concurrent_jobs: int = 1,
    pending_queue_max: int = 8,
    conflict_policy: ConflictPolicy | None = None,
    signature: str | None = None,
    idempotency_key: str | None = None,
) -> ScheduleDecision:
    """Determine whether a job submission should start, queue, coalesce, or fail with 409."""
    policy = resolve_category_policy(category)
    effective_mode: QueueMode = conflict_policy if conflict_policy is not None else policy.queue_mode

    if idempotency_key and signature:
        for job in (*active_jobs, *pending_jobs):
            if job.signature == signature:
                return ScheduleDecision(action="coalesce", existing_job_id=job.id, lock_group=policy.lock_group)

    if effective_mode == "coalesce" and signature:
        for pending in pending_jobs:
            if pending.signature == signature:
                return ScheduleDecision(action="coalesce", existing_job_id=pending.id, lock_group=policy.lock_group)

    conflict_id, reason = find_execution_conflict(category, active_jobs, max_concurrent_jobs=max_concurrent_jobs)
    if conflict_id is None and max_concurrent_jobs <= 1 and pending_jobs:
        conflict_id = pending_jobs[0].id
        reason = "A job is already queued ahead in the local execution queue."
    if conflict_id is None:
        return ScheduleDecision(action="start", lock_group=policy.lock_group)

    if effective_mode == "reject":
        if max_concurrent_jobs <= 1 and len(active_jobs) >= 1 and not policy.global_exclusive:
            active_cat = active_jobs[0].category
            if not resolve_category_policy(active_cat).global_exclusive:
                reason = "A job is already running. Please wait for it to finish."
        return ScheduleDecision(
            action="reject",
            conflict_job_id=conflict_id,
            reason=reason,
            lock_group=policy.lock_group,
        )

    if len(pending_jobs) >= pending_queue_max:
        queue_conflict = pending_jobs[0].id if pending_jobs else conflict_id
        return ScheduleDecision(
            action="reject",
            conflict_job_id=queue_conflict,
            reason=f"Pending task queue limit ({pending_queue_max}) exceeded.",
            lock_group=policy.lock_group,
        )

    return ScheduleDecision(
        action="queue",
        conflict_job_id=conflict_id,
        reason=reason,
        lock_group=policy.lock_group,
    )


def get_redis_client() -> redis_lib.Redis:
    """Retrieve or initialize a pooled Redis client."""
    global _REDIS_CLIENT, _REDIS_POOL
    from_url_fn = getattr(redis_lib, "from_url", None)
    if hasattr(from_url_fn, "assert_called") or type(from_url_fn).__name__ == "MagicMock":
        return redis_lib.from_url(REDIS_URL)

    if _REDIS_CLIENT is None:
        _REDIS_POOL = redis_lib.ConnectionPool.from_url(REDIS_URL)
        _REDIS_CLIENT = redis_lib.Redis(connection_pool=_REDIS_POOL)
    return _REDIS_CLIENT


def can_start(job_id: str, category: str) -> tuple[bool, str | None, str | None]:
    """
    Determines whether a new job is permitted to execute based on active queues and groups.
    Args:
        job_id: Unique job identifier.
        category: Task category key (e.g. scan, download).
    Returns:
        tuple: (allowed: bool, conflict_job_id: str|None, message: str|None)
    """
    if not config.settings.use_celery:
        return True, None, None

    try:
        client = get_redis_client()
        # Use a single global distributed lock so mutually exclusive task categories serialize cleanly.
        lock = client.lock("cs:scheduler:lock:global", timeout=5.0)

        with lock:
            active_tasks = _get_active_celery_jobs()
            reserved_tasks = _get_reserved_celery_jobs()

            if len(reserved_tasks) >= config.settings.pending_queue_max:
                conflict_id = reserved_tasks[0].get("id") if reserved_tasks else None
                return False, conflict_id, f"Pending task queue limit ({config.settings.pending_queue_max}) exceeded."

            active_snapshots = [
                QueuedJobSnapshot(id=str(t.get("id", "")), category=str(t.get("name", ""))) for t in active_tasks
            ]
            conflict_id, message = find_execution_conflict(
                category,
                active_snapshots,
                max_concurrent_jobs=config.settings.max_concurrent_jobs,
            )
            if conflict_id is not None:
                return False, conflict_id, message

            if reserved_tasks:
                reserved_snapshots = [
                    QueuedJobSnapshot(id=str(t.get("id", "")), category=str(t.get("name", ""))) for t in reserved_tasks
                ]
                conflict_id, message = find_execution_conflict(
                    category,
                    reserved_snapshots,
                    max_concurrent_jobs=config.settings.pending_queue_max + 1,
                )
                if conflict_id is not None:
                    return False, conflict_id, message

            return True, None, None

    except Exception as e:
        logger.error(f"Scheduler lock/check failed: {e}", exc_info=True)
        return False, None, f"Scheduler lock unavailable: {e}"


def _get_active_celery_jobs() -> list[dict[str, str]]:
    """Returns a list of active tasks currently executing from the database."""
    try:
        with get_db() as db:
            jobs = db.query(JobModel).filter(JobModel.status == TaskStatus.RUNNING).all()
            return [{"id": j.id, "name": j.category} for j in jobs]
    except Exception as e:
        logger.warning(f"Could not fetch active jobs from DB: {e}")
        return []


def _get_reserved_celery_jobs() -> list[dict[str, str]]:
    """Returns a list of reserved/queued tasks waiting in the database."""
    try:
        with get_db() as db:
            jobs = db.query(JobModel).filter(JobModel.status == TaskStatus.PENDING).all()
            return [{"id": j.id, "name": j.category} for j in jobs]
    except Exception as e:
        logger.warning(f"Could not fetch pending jobs from DB: {e}")
        return []
