import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from csf_downloader.core.config import APP_VERSION
from csf_downloader.core.logger import setup_logger
from csf_downloader.db.db import init_db
from csf_downloader.executor import executor
from csf_downloader.services.collection import CollectionManager
from csf_downloader.web.errors import (
    ApiError,
    api_error_handler,
    format_http_exception,
    format_validation_exception,
)
from csf_downloader.web.models import HealthResponse
from csf_downloader.web.routes.v1 import api_v1_router

# --- CONFIGURATION ---
APP_NAME = "CSF Downloader"

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
DEPOT_DIR = os.getenv("DEPOT_DOWNLOAD_DIR")
MANIFEST_DIR = os.getenv("HARVESTED_MANIFEST_DIR")

_DEFAULT_LOCAL_ORIGIN_REGEX = (
    r"^https?://("
    r"localhost|127\.0\.0\.1|\[::1\]|"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
    r"[a-zA-Z0-9-]+(\.local)?"
    r")(:\d+)?$"
)


def _get_allowed_cors_origins() -> list[str]:
    """Parse explicit CORS_ORIGINS comma-separated overrides if configured."""
    raw = os.getenv("CORS_ORIGINS", "")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


logger = logging.getLogger("endpoint")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize logging, database schema, and recover interrupted jobs on startup."""
    setup_logger(verbose=(LOG_LEVEL.upper() == "DEBUG"))
    logger.info("Service starting. Initializing database...")
    init_db()
    reconciled = await asyncio.to_thread(executor.reconcile_stale_jobs)
    if reconciled:
        logger.warning(f"Reconciled {len(reconciled)} stale interrupted job(s) on startup")
    yield


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
app.state.collection_mgr = CollectionManager(depot_dir=DEPOT_DIR, manifest_dir=MANIFEST_DIR, verbose=False)
app.state.executor = executor

app.add_middleware(
    CORSMiddleware,
    allow_origins=_get_allowed_cors_origins(),
    allow_origin_regex=_DEFAULT_LOCAL_ORIGIN_REGEX,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Content-Type",
        "X-API-Key",
        "Authorization",
        "Idempotency-Key",
        "Last-Event-ID",
        "If-None-Match",
        "Cache-Control",
        "Pragma",
    ],
    expose_headers=["ETag"],
)

app.add_exception_handler(ApiError, api_error_handler)  # type: ignore[arg-type]


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Serialize HTTPException uniformly using the v1 JSON error envelope."""
    return format_http_exception(exc)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Serialize validation errors uniformly using the v1 JSON error envelope."""
    logger.error(f"422 Validation Error: {exc.errors()}")
    return format_validation_exception(exc)


@app.get("/health", response_model=HealthResponse, tags=["System"])
def health() -> HealthResponse:
    """Public unauthenticated liveness probe."""
    return HealthResponse(
        status="ok",
        app=APP_NAME.lower().replace(" ", "-"),
        version=APP_VERSION,
        api_version="v1",
    )


app.include_router(api_v1_router)


def start() -> None:
    """Entrypoint for starting the API server."""
    port = int(os.getenv("PORT", "58101"))
    reload = os.getenv("APP_ENV", "dev").lower() == "dev"
    uvicorn.run("csf_downloader.web.main:app", host="0.0.0.0", port=port, reload=reload)


if __name__ == "__main__":
    start()
