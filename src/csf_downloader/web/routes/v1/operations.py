import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse

from csf_downloader.executor.interfaces import IJobExecutor
from csf_downloader.web.deps import get_executor, get_idempotency_key, require_api_key
from csf_downloader.web.models import CleanRequest, ErrorEnvelope, JobResource, TaskRequest
from csf_downloader.web.routes.v1.helpers import respond_with_job

operations_router = APIRouter(prefix="/operations", tags=["Operations"], dependencies=[Depends(require_api_key)])

_JOB_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"model": JobResource, "description": "Coalesced or idempotent existing job."},
    409: {"model": ErrorEnvelope, "description": "Job conflict or pending queue limit reached."},
}


def get_task_desc(task_key: str, kwargs: dict[str, Any] | None) -> str:
    """Build a human-readable task description for job history."""
    kwargs = kwargs or {}
    base_name = task_key.replace("_", " ").title()
    app_id = kwargs.get("app_id")
    build_id = kwargs.get("build_id")

    if app_id and build_id:
        return f"{base_name} (App ID: {app_id}, Build ID: {build_id})"
    if app_id:
        return f"{base_name} (App ID: {app_id})"
    return f"{base_name} (All)"


async def dispatch_task(
    task_key: str,
    exe: IJobExecutor,
    kwargs: dict[str, Any] | None = None,
    *,
    conflict_policy: str | None = None,
    idempotency_key: str | None = None,
) -> JSONResponse:
    """Submit a registered task through the category scheduler and return 202/200 JSON."""
    payload = kwargs or {}
    job_id = str(uuid.uuid4())
    desc = get_task_desc(task_key, payload)
    submission = await exe.submit_job(
        job_id=job_id,
        command=desc,
        category=task_key,
        targets=payload,
        conflict_policy=conflict_policy,
        idempotency_key=idempotency_key,
    )
    return respond_with_job(submission)


@operations_router.post("/sync", response_model=JobResource, status_code=202, responses=_JOB_RESPONSES)
async def sync_collection(
    payload: Annotated[TaskRequest | None, Body()] = None,
    idempotency_key: str | None = Depends(get_idempotency_key),
    exe: IJobExecutor = Depends(get_executor),
) -> JSONResponse:
    """Scan local files and poll Steam for new builds across the collection or one app."""
    req = payload or TaskRequest()
    return await dispatch_task(
        "scan_and_sync",
        exe,
        {"app_id": req.app_id} if req.app_id else None,
        conflict_policy=req.conflict_policy,
        idempotency_key=idempotency_key,
    )


@operations_router.post("/harvest", response_model=JobResource, status_code=202, responses=_JOB_RESPONSES)
async def harvest_manifests(
    payload: Annotated[TaskRequest | None, Body()] = None,
    idempotency_key: str | None = Depends(get_idempotency_key),
    exe: IJobExecutor = Depends(get_executor),
) -> JSONResponse:
    """Harvest missing or specific manifests."""
    req = payload or TaskRequest()
    return await dispatch_task(
        "harvest_manifest",
        exe,
        {"app_id": req.app_id, "force": req.force},
        conflict_policy=req.conflict_policy,
        idempotency_key=idempotency_key,
    )


@operations_router.post("/filter", response_model=JobResource, status_code=202, responses=_JOB_RESPONSES)
async def filter_manifests(
    payload: Annotated[TaskRequest | None, Body()] = None,
    idempotency_key: str | None = Depends(get_idempotency_key),
    exe: IJobExecutor = Depends(get_executor),
) -> JSONResponse:
    """Regenerate filtered manifest artifacts using filter rules."""
    req = payload or TaskRequest()
    return await dispatch_task(
        "filter_manifest",
        exe,
        {"app_id": req.app_id, "build_id": req.build_id, "force": req.force},
        conflict_policy=req.conflict_policy,
        idempotency_key=idempotency_key,
    )


@operations_router.post("/harvest-filter", response_model=JobResource, status_code=202, responses=_JOB_RESPONSES)
async def harvest_filter_collection(
    payload: Annotated[TaskRequest | None, Body()] = None,
    idempotency_key: str | None = Depends(get_idempotency_key),
    exe: IJobExecutor = Depends(get_executor),
) -> JSONResponse:
    """Sequentially harvest missing manifests and then filter them."""
    req = payload or TaskRequest()
    return await dispatch_task(
        "harvest_and_filter_manifest",
        exe,
        {"app_id": req.app_id} if req.app_id else None,
        conflict_policy=req.conflict_policy,
        idempotency_key=idempotency_key,
    )


@operations_router.post("/download", response_model=JobResource, status_code=202, responses=_JOB_RESPONSES)
async def download_depots(
    payload: Annotated[TaskRequest | None, Body()] = None,
    idempotency_key: str | None = Depends(get_idempotency_key),
    exe: IJobExecutor = Depends(get_executor),
) -> JSONResponse:
    """Download depots for tracked collection games or a specific build."""
    req = payload or TaskRequest()
    return await dispatch_task(
        "download_depot",
        exe,
        {"app_id": req.app_id, "build_id": req.build_id, "force": req.force},
        conflict_policy=req.conflict_policy,
        idempotency_key=idempotency_key,
    )


@operations_router.post("/verify", response_model=JobResource, status_code=202, responses=_JOB_RESPONSES)
async def verify_depots(
    payload: Annotated[TaskRequest | None, Body()] = None,
    idempotency_key: str | None = Depends(get_idempotency_key),
    exe: IJobExecutor = Depends(get_executor),
) -> JSONResponse:
    """Run integrity verification on downloaded depots."""
    req = payload or TaskRequest()
    return await dispatch_task(
        "verify_depot",
        exe,
        {
            "app_id": req.app_id,
            "build_id": req.build_id,
            "force": req.force,
            "clean": req.clean,
            "prune": req.prune,
        },
        conflict_policy=req.conflict_policy,
        idempotency_key=idempotency_key,
    )


@operations_router.post("/download-verify", response_model=JobResource, status_code=202, responses=_JOB_RESPONSES)
async def download_verify_collection(
    payload: Annotated[TaskRequest | None, Body()] = None,
    idempotency_key: str | None = Depends(get_idempotency_key),
    exe: IJobExecutor = Depends(get_executor),
) -> JSONResponse:
    """Sequentially download missing depots and then verify them."""
    req = payload or TaskRequest()
    return await dispatch_task(
        "download_and_verify_depot",
        exe,
        {"app_id": req.app_id} if req.app_id else None,
        conflict_policy=req.conflict_policy,
        idempotency_key=idempotency_key,
    )


@operations_router.post("/clean", response_model=JobResource, status_code=202, responses=_JOB_RESPONSES)
async def clean_collection(
    payload: Annotated[CleanRequest | None, Body()] = None,
    idempotency_key: str | None = Depends(get_idempotency_key),
    exe: IJobExecutor = Depends(get_executor),
) -> JSONResponse:
    """Archive old manifests and delete unarchived depots beyond retention thresholds."""
    req = payload or CleanRequest()
    kwargs: dict[str, Any] = {}
    if req.app_id:
        kwargs["app_id"] = req.app_id
    if req.build_id:
        kwargs["build_id"] = req.build_id
    if req.clean_after is not None:
        kwargs["clean_after"] = req.clean_after
    if req.purge_after is not None:
        kwargs["purge_after"] = req.purge_after
    return await dispatch_task(
        "clean_collection",
        exe,
        kwargs or None,
        conflict_policy=req.conflict_policy,
        idempotency_key=idempotency_key,
    )
