from typing import Any

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class ApiError(HTTPException):
    """Structured domain error serialized using the standard /api/v1 error envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Initialize an API error with HTTP status, stable machine code, and details."""
        super().__init__(status_code=status_code, detail=message, headers=headers)
        self.code = code
        self.message = message
        self.details = details


def error_payload(code: str, message: str, *, details: Any = None) -> dict[str, Any]:
    """Build the canonical error envelope dict used across all /api/v1 responses."""
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
        }
    }


def _http_status_to_code(status_code: int) -> str:
    """Map standard HTTP status codes to stable snake_case machine error codes."""
    mapping = {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        422: "validation_error",
        429: "rate_limited",
        500: "internal_error",
        503: "service_unavailable",
    }
    return mapping.get(status_code, f"http_{status_code}")


async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    """Serialize explicit ApiError exceptions into standard JSON error envelopes."""
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(exc.code, exc.message, details=exc.details),
        headers=exc.headers,
    )


def format_http_exception(exc: HTTPException) -> JSONResponse:
    """Convert a FastAPI HTTPException into the standard /api/v1 JSON error envelope."""
    detail = exc.detail
    if isinstance(detail, dict) and isinstance(detail.get("error"), dict):
        content = detail
    elif isinstance(detail, dict):
        code = str(detail.get("code") or _http_status_to_code(exc.status_code))
        message = str(detail.get("message") or detail.get("detail") or "Request failed.")
        details = detail.get("details")
        if details is None:
            extra = {k: v for k, v in detail.items() if k not in {"code", "message", "detail"}}
            details = extra or None
        content = error_payload(code, message, details=details)
    else:
        content = error_payload(_http_status_to_code(exc.status_code), str(detail or "Request failed."))

    return JSONResponse(
        status_code=exc.status_code,
        content=content,
        headers=getattr(exc, "headers", None) or {},
    )


def format_validation_exception(exc: RequestValidationError) -> JSONResponse:
    """Convert Pydantic/FastAPI RequestValidationError into the standard /api/v1 422 envelope."""
    return JSONResponse(
        status_code=422,
        content=error_payload(
            "validation_error",
            "Request validation failed.",
            details=jsonable_encoder(exc.errors()),
        ),
    )
