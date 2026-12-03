import hashlib
import json
import re
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from csf_downloader.executor.interfaces import JobSubmissionResult
from csf_downloader.web.errors import ApiError
from csf_downloader.web.models import JobResource

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def validate_job_id(job_id: str) -> str:
    """Validate URL path job_id format and reject invalid identifiers with 400."""
    if not _JOB_ID_RE.fullmatch(job_id):
        raise ApiError(400, "invalid_job_id", "Invalid job_id format.")
    return job_id


def compute_etag(payload: Any) -> str:
    """Compute a deterministic quoted SHA-256 ETag for JSON-serializable payloads."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:32]
    return f'"{digest}"'


def matches_etag(if_none_match: str | None, current_etag: str) -> bool:
    """Check whether an HTTP If-None-Match header matches current_etag."""
    if not if_none_match:
        return False
    stripped_current = current_etag.removeprefix("W/").strip()
    for candidate in (part.strip() for part in if_none_match.split(",")):
        if candidate == "*":
            return True
        if candidate.removeprefix("W/").strip() == stripped_current:
            return True
    return False


def json_with_etag(request: Request, payload: Any) -> Response:
    """Return 304 Not Modified when If-None-Match matches payload ETag, else 200 JSONResponse."""
    etag = compute_etag(payload)
    if matches_etag(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
    return JSONResponse(status_code=200, content=payload, headers={"ETag": etag, "Cache-Control": "no-cache"})


def respond_with_job(submission: JobSubmissionResult) -> JSONResponse:
    """Serialize a JobSubmissionResult with 202 Accepted (new/queued) or 200 OK (coalesced)."""
    payload = JobResource(
        **submission.job,
        deduplicated=(submission.outcome == "coalesced"),
    ).model_dump()
    status_code = 200 if submission.outcome == "coalesced" else 202
    return JSONResponse(status_code=status_code, content=payload)


def format_sse_event(event: str, data: dict[str, Any], *, event_id: str | None = None) -> str:
    """Format a structured payload as an SSE frame."""
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, separators=(',', ':'), default=str)}")
    return "\n".join(lines) + "\n\n"
