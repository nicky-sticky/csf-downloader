import hmac
import os
from typing import Annotated

from fastapi import Header, Query, Request

from csf_downloader.executor.interfaces import IJobExecutor
from csf_downloader.services.collection import CollectionManager
from csf_downloader.web.errors import ApiError


def get_configured_api_key() -> str | None:
    """Return the active BRIDGE_API_KEY from the environment, or None when unset or blank."""
    raw = os.getenv("BRIDGE_API_KEY")
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def is_valid_api_key(candidate: str | None, *, expected: str | None = None) -> bool:
    """Validate a caller-supplied API key with constant-time comparison; fails closed when unconfigured."""
    configured = get_configured_api_key() if expected is None else (expected.strip() or None)
    if configured is None:
        return False
    if not candidate:
        return False
    return hmac.compare_digest(candidate.strip(), configured)


async def require_api_key(
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    authorization: Annotated[str | None, Header()] = None,
    api_key: Annotated[str | None, Query()] = None,
) -> str | None:
    """Validate BRIDGE_API_KEY via X-API-Key, Bearer token, or ?api_key= query param; rejects when unconfigured."""
    candidate = x_api_key
    if not candidate and authorization:
        scheme, _, token = authorization.strip().partition(" ")
        if scheme.lower() == "bearer" and token:
            candidate = token.strip()
    if not candidate and api_key:
        candidate = api_key

    if get_configured_api_key() is None:
        raise ApiError(503, "api_key_not_configured", "API key isn't configured on the server")
    if not is_valid_api_key(candidate):
        raise ApiError(401, "unauthorized", "Invalid API key")
    return candidate


async def get_idempotency_key(
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str | None:
    """Normalize and validate an optional Idempotency-Key request header."""
    if idempotency_key is None:
        return None
    cleaned = idempotency_key.strip()
    if not cleaned:
        return None
    if len(cleaned) > 128:
        raise ApiError(422, "invalid_idempotency_key", "Idempotency-Key header must not exceed 128 characters.")
    return cleaned


def get_collection_mgr(request: Request) -> CollectionManager:
    """Retrieve the shared CollectionManager attached to FastAPI app state."""
    return request.app.state.collection_mgr


def get_executor(request: Request) -> IJobExecutor:
    """Retrieve the shared IJobExecutor instance attached to FastAPI app state."""
    return request.app.state.executor
