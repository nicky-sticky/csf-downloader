from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends

from csf_downloader.core import config
from csf_downloader.core.utils import read_json, write_json
from csf_downloader.services.collection import CollectionManager
from csf_downloader.web.deps import get_collection_mgr, require_api_key
from csf_downloader.web.errors import ApiError
from csf_downloader.web.events import event_broker
from csf_downloader.web.models import SuccessResponse

config_router = APIRouter(dependencies=[Depends(require_api_key)])

CREDS_PATH = Path(config.PROJECT_ROOT) / "creds.json"
EXCLUDES_PATH = Path(config.PROJECT_ROOT) / "excludes.json"


@config_router.get("/credentials", tags=["Credentials"])
def get_credentials() -> Any:
    """Return current provider credentials from creds.json."""
    return read_json(CREDS_PATH)


@config_router.put("/credentials", response_model=SuccessResponse, tags=["Credentials"])
def update_credentials(
    creds: dict[str, Any] = Body(...),
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> SuccessResponse:
    """Replace creds.json contents and reload active harvester credentials."""
    if not write_json(CREDS_PATH, creds):
        raise ApiError(500, "credentials_write_failed", "Failed to save credentials file.")
    if mgr and hasattr(mgr, "reload_credentials"):
        mgr.reload_credentials()
    event_broker.publish("credentials.updated", {})
    return SuccessResponse(success=True)


@config_router.get("/excludes", tags=["Excludes"])
def get_excludes() -> Any:
    """Return current depot exclusion rules from excludes.json."""
    return read_json(EXCLUDES_PATH)


@config_router.put("/excludes", response_model=SuccessResponse, tags=["Excludes"])
def update_excludes(data: dict[str, Any] = Body(...)) -> SuccessResponse:
    """Replace excludes.json contents."""
    if not write_json(EXCLUDES_PATH, data):
        raise ApiError(500, "excludes_write_failed", "Failed to save excludes file.")
    event_broker.publish("excludes.updated", {})
    return SuccessResponse(success=True)
