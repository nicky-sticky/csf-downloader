import os
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse

from csf_downloader.core import config
from csf_downloader.web.deps import require_api_key
from csf_downloader.web.events import event_broker
from csf_downloader.web.models import SystemConfigResponse

system_router = APIRouter(dependencies=[Depends(require_api_key)])


def _parse_event_cursor(raw: str | None) -> int | None:
    """Parse an integer event cursor from Last-Event-ID header or ?after= query param."""
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


@system_router.get("/system/config", response_model=SystemConfigResponse, tags=["System"])
def get_system_config() -> SystemConfigResponse:
    """Return runtime system environment paths, version, and operational limits."""
    return SystemConfigResponse(
        app_name="CSF Downloader",
        app_version=config.APP_VERSION,
        api_version="v1",
        clean_builds_after=int(os.getenv("CLEAN_BUILDS_AFTER", "1")),
        purge_builds_after=int(os.getenv("PURGE_BUILDS_AFTER", "0")),
        depot_dir=os.getenv("DEPOT_DOWNLOAD_DIR"),
        manifest_dir=os.getenv("HARVESTED_MANIFEST_DIR"),
        max_concurrent_jobs=config.settings.max_concurrent_jobs if config.settings.use_celery else 1,
        pending_queue_max=config.settings.pending_queue_max,
    )


@system_router.get("/events", tags=["System"])
async def stream_global_events(
    request: Request,
    after: str | None = None,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Stream real-time global server events (jobs, collection, config) over SSE."""
    cursor = _parse_event_cursor(
        after if after is not None else (last_event_id_header or request.headers.get("last-event-id"))
    )

    async def event_generator() -> AsyncIterator[str]:
        yield ": connected\n\n"
        async for server_event in event_broker.subscribe(last_event_id=cursor):
            if await request.is_disconnected():
                break
            if server_event is None:
                yield ": keepalive\n\n"
            else:
                yield server_event.to_sse()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
