import asyncio
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from csf_downloader.core.logger import JOB_LOG_DIR
from csf_downloader.executor.base import read_log_tail
from csf_downloader.executor.interfaces import IJobExecutor
from csf_downloader.models import TaskStatus
from csf_downloader.web.deps import get_executor, require_api_key
from csf_downloader.web.errors import ApiError
from csf_downloader.web.models import (
    JobCancelResponse,
    JobClearResponse,
    JobDeleteResponse,
    JobLogLine,
    JobResource,
    JobsListResponse,
)
from csf_downloader.web.routes.v1.helpers import format_sse_event, validate_job_id

jobs_router = APIRouter(prefix="/jobs", tags=["Jobs"], dependencies=[Depends(require_api_key)])


@jobs_router.get("", response_model=JobsListResponse)
async def list_jobs(
    status: Annotated[str | None, Query()] = None,
    category: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    exe: IJobExecutor = Depends(get_executor),
) -> dict[str, Any]:
    """List paginated job execution history with optional status/category filtering."""
    items, total = await asyncio.to_thread(
        exe.query_jobs,
        limit=limit,
        offset=offset,
        status=status,
        category=category,
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@jobs_router.delete("", response_model=JobClearResponse)
async def clear_jobs(
    only_completed: Annotated[bool, Query()] = False,
    exe: IJobExecutor = Depends(get_executor),
) -> JobClearResponse:
    """Clear persisted job records (or only completed/failed/cancelled rows)."""
    submit_lock = getattr(exe, "_submit_lock", None)
    if not only_completed and isinstance(submit_lock, asyncio.Lock):
        async with submit_lock:
            await asyncio.to_thread(exe.clear_jobs, False)
    else:
        await asyncio.to_thread(exe.clear_jobs, only_completed)
    return JobClearResponse(cleared=True, only_completed=only_completed)


@jobs_router.get("/{job_id}", response_model=JobResource)
def get_job(job_id: str, exe: IJobExecutor = Depends(get_executor)) -> dict[str, Any]:
    """Retrieve detailed status for a specific job."""
    validate_job_id(job_id)
    job = exe.get_job(job_id)
    if not job:
        raise ApiError(404, "job_not_found", f"Job '{job_id}' not found.")
    return {**job, "deduplicated": False}


@jobs_router.delete("/{job_id}", response_model=JobDeleteResponse)
async def delete_job(job_id: str, exe: IJobExecutor = Depends(get_executor)) -> JobDeleteResponse:
    """Delete a single terminal job record and its persisted log file."""
    validate_job_id(job_id)
    outcome = await asyncio.to_thread(exe.delete_job, job_id)
    if outcome == "not_found":
        raise ApiError(404, "job_not_found", f"Job '{job_id}' not found.")
    if outcome == "active":
        raise ApiError(409, "job_active", "Cannot delete a running or queued job; cancel it first.")
    return JobDeleteResponse(job_id=job_id, deleted=True)


@jobs_router.post("/{job_id}/cancel", response_model=JobCancelResponse)
async def cancel_job(job_id: str, exe: IJobExecutor = Depends(get_executor)) -> JobCancelResponse:
    """Cancel a running or pending job."""
    validate_job_id(job_id)
    existing = await asyncio.to_thread(exe.get_job, job_id)
    if existing is None:
        raise ApiError(404, "job_not_found", f"Job '{job_id}' not found.")

    cancelled = await exe.cancel_job(job_id)
    latest = await asyncio.to_thread(exe.get_job, job_id) or existing
    if not cancelled:
        raise ApiError(409, "job_not_cancellable", "No active task found to cancel.")
    return JobCancelResponse(
        job_id=job_id,
        status=str(latest.get("status") or TaskStatus.CANCELLED.value),
        cancelled=True,
    )


@jobs_router.get("/{job_id}/events")
async def stream_job_events(
    job_id: str,
    request: Request,
    after: str | None = None,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    exe: IJobExecutor = Depends(get_executor),
) -> StreamingResponse:
    """Stream cursor-resumable SSE snapshot, log, and status updates for a job."""
    validate_job_id(job_id)
    job = await asyncio.to_thread(exe.get_job, job_id)
    if not job:
        raise ApiError(404, "job_not_found", f"Job '{job_id}' not found.")

    cursor = after if after is not None else (last_event_id_header or request.headers.get("last-event-id"))

    async def event_generator() -> AsyncIterator[str]:
        yield format_sse_event("snapshot", {**job, "deduplicated": False})

        async for frame in exe.stream_output(job_id, after=cursor, include_heartbeat=True):
            if await request.is_disconnected():
                break
            frame_type = frame.get("type")
            if frame_type == "telemetry":
                event_cursor = frame.get("cursor")
                if event_cursor is None and frame.get("seq") is not None:
                    event_cursor = str(frame["seq"])
                yield format_sse_event(
                    "log",
                    {
                        "job_id": job_id,
                        "source": frame.get("source", "log"),
                        "data": frame.get("data", ""),
                        "seq": frame.get("seq"),
                        "cursor": str(event_cursor) if event_cursor is not None else None,
                        "timestamp": frame.get("timestamp"),
                    },
                    event_id=str(event_cursor) if event_cursor is not None else None,
                )
            elif frame_type == "status":
                status_val = str(frame.get("status") or "")
                latest = await asyncio.to_thread(exe.get_job, job_id)
                yield format_sse_event(
                    "status",
                    {
                        "job_id": job_id,
                        "status": status_val,
                        "exit_code": latest.get("exit_code")
                        if (latest and latest.get("exit_code") is not None)
                        else frame.get("exit_code"),
                        "started_at": latest.get("started_at") if latest else frame.get("started_at"),
                        "finished_at": latest.get("finished_at") if latest else frame.get("finished_at"),
                        "error": latest.get("error") if latest else frame.get("error"),
                    },
                )
                if status_val in ("completed", "failed", "cancelled"):
                    break
            elif frame_type == "heartbeat":
                yield ": keepalive\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@jobs_router.get("/{job_id}/log", response_model=list[JobLogLine])
def get_job_log(
    job_id: str,
    limit: Annotated[int, Query(ge=0, le=10000)] = 2000,
    exe: IJobExecutor = Depends(get_executor),
) -> list[dict[str, Any]]:
    """Return persisted tail log lines for a specific job from disk."""
    validate_job_id(job_id)
    if exe.get_job(job_id) is None:
        raise ApiError(404, "job_not_found", f"Job '{job_id}' not found.")
    if limit <= 0:
        return []
    log_root = JOB_LOG_DIR.resolve()
    log_file = (log_root / f"{job_id}.log").resolve()
    if not log_file.is_relative_to(log_root):
        raise ApiError(400, "invalid_job_id", "Invalid job_id format.")
    if not log_file.exists():
        return []
    try:
        lines, start_idx = read_log_tail(log_file, limit=limit)
    except OSError:
        return []

    return [
        {"seq": idx, "cursor": str(idx), "source": "log", "data": line}
        for idx, line in enumerate(lines, start=start_idx)
    ]
