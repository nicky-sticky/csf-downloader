from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorBody(BaseModel):
    """Structured error object embedded inside ErrorEnvelope."""

    code: str
    message: str
    details: Any = None


class ErrorEnvelope(BaseModel):
    """Canonical error response body across all /api/v1 endpoints."""

    error: ErrorBody


class HealthResponse(BaseModel):
    """Unauthenticated service liveness response payload."""

    status: str
    app: str
    version: str
    api_version: str = "v1"


class SystemConfigResponse(BaseModel):
    """Runtime system and environment configuration response."""

    app_name: str
    app_version: str
    api_version: str = "v1"
    clean_builds_after: int
    purge_builds_after: int = 0
    depot_dir: str | None = None
    manifest_dir: str | None = None
    max_concurrent_jobs: int = 1
    pending_queue_max: int = 8


class AddGameRequest(BaseModel):
    """Payload to add a Steam game to collection tracking."""

    app_id: str = Field(min_length=1)
    app_name: str | None = None


class ArchiveRequest(BaseModel):
    """Payload to add .archived safeguards on manifests and/or depots."""

    build_id: str | None = None
    manifests: bool = True
    depots: bool = True


class TaskRequest(BaseModel):
    """Payload for background pipeline operation triggers."""

    app_id: str | None = None
    build_id: str | None = None
    force: bool = False
    clean: bool = True
    prune: bool = False
    conflict_policy: Literal["queue", "reject"] | None = None


class CleanRequest(BaseModel):
    """Payload for retention cleanup triggers."""

    app_id: str | None = None
    build_id: str | None = None
    clean_after: int | None = None
    purge_after: int | None = None
    conflict_policy: Literal["queue", "reject"] | None = None


class JobResource(BaseModel):
    """Normalized job representation across all /api/v1 endpoints."""

    id: str
    command: str
    category: str
    lock_group: str | None = None
    status: str
    exit_code: int | None = None
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    deduplicated: bool = False


class JobsListResponse(BaseModel):
    """Paginated response payload for GET /api/v1/jobs."""

    items: list[JobResource]
    total: int
    limit: int
    offset: int


class JobCancelResponse(BaseModel):
    """Response payload for POST /api/v1/jobs/{job_id}/cancel."""

    job_id: str
    status: str
    cancelled: bool


class JobClearResponse(BaseModel):
    """Response payload for DELETE /api/v1/jobs."""

    cleared: bool
    only_completed: bool


class JobDeleteResponse(BaseModel):
    """Response payload for DELETE /api/v1/jobs/{job_id}."""

    job_id: str
    deleted: bool


class JobLogLine(BaseModel):
    """Single persisted log line entry returned by GET /api/v1/jobs/{job_id}/log."""

    seq: int
    cursor: str
    source: str = "log"
    data: str


class SuccessResponse(BaseModel):
    """Generic mutation acknowledgement response."""

    success: bool = True
