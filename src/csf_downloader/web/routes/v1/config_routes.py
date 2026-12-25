from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends

from csf_downloader.core import config
from csf_downloader.core.utils import read_json, write_json
from csf_downloader.models import _as_bool, _as_str
from csf_downloader.services.collection import CollectionManager
from csf_downloader.web.deps import get_collection_mgr, require_api_key
from csf_downloader.web.errors import ApiError
from csf_downloader.web.events import event_broker
from csf_downloader.web.models import SuccessResponse

config_router = APIRouter(dependencies=[Depends(require_api_key)])

CREDS_PATH = Path(config.PROJECT_ROOT) / "creds.json"
EXCLUDES_PATH = Path(config.PROJECT_ROOT) / "excludes.json"

CREDS_TOKEN_KEYS = ("github_token", "manifesthub_api_key", "hubcapdb_api_key", "ryuu_api_key")
CREDS_ENABLED_KEYS = ("github_enabled", "manifesthub_enabled", "hubcapdb_enabled", "ryuu_enabled")


def _validate_credentials(creds: dict[str, Any]) -> dict[str, Any]:
    """Validate a credentials payload against the CredsFile contract, coercing known fields."""
    allowed = set(CREDS_TOKEN_KEYS) | set(CREDS_ENABLED_KEYS)
    unknown = sorted(set(creds) - allowed)
    if unknown:
        raise ApiError(422, "unknown_credential_keys", f"Unknown credential keys: {', '.join(unknown)}")

    validated: dict[str, Any] = {}
    for key in CREDS_TOKEN_KEYS:
        if key in creds:
            validated[key] = _as_str(creds[key])
    for key in CREDS_ENABLED_KEYS:
        if key in creds:
            validated[key] = _as_bool(creds[key])
    return validated


def _is_str_mapping(value: Any) -> bool:
    """True when value is a dict whose values are all strings."""
    return isinstance(value, dict) and all(isinstance(v, str) for v in value.values())


def _validate_excludes(data: dict[str, Any]) -> dict[str, Any]:
    """Validate an excludes.json payload against the ExcludesFile contract."""
    for key, section in data.items():
        if not isinstance(section, dict):
            raise ApiError(422, "invalid_excludes_payload", f"Excludes section '{key}' must be an object.")
        if key == "global":
            if not _is_str_mapping(section):
                raise ApiError(
                    422, "invalid_excludes_payload", "The 'global' section must map depot IDs to reason strings."
                )
            continue
        appname = section.get("_appname")
        if appname is not None and not isinstance(appname, str):
            raise ApiError(422, "invalid_excludes_payload", f"'_appname' in section '{key}' must be a string.")
        common = section.get("common")
        if common is not None and not _is_str_mapping(common):
            raise ApiError(
                422, "invalid_excludes_payload", f"'common' in section '{key}' must map depot IDs to reason strings."
            )
    return data


@config_router.get("/credentials", tags=["Credentials"])
def get_credentials() -> Any:
    """Return current provider credentials from creds.json."""
    return read_json(CREDS_PATH)


@config_router.put("/credentials", response_model=SuccessResponse, tags=["Credentials"])
def update_credentials(
    creds: dict[str, Any] = Body(...),
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> SuccessResponse:
    """Merge validated provider credentials into creds.json and reload the harvester."""
    validated = _validate_credentials(creds)
    merged = {**(read_json(CREDS_PATH) or {}), **validated}
    if not write_json(CREDS_PATH, merged):
        raise ApiError(500, "credentials_write_failed", "Couldn't save settings")
    if mgr:
        mgr.reload_credentials()
    event_broker.publish("credentials.updated", {})
    return SuccessResponse(success=True)


@config_router.get("/excludes", tags=["Excludes"])
def get_excludes() -> Any:
    """Return current depot exclusion rules from excludes.json."""
    return read_json(EXCLUDES_PATH)


@config_router.put("/excludes", response_model=SuccessResponse, tags=["Excludes"])
def update_excludes(data: dict[str, Any] = Body(...)) -> SuccessResponse:
    """Replace excludes.json contents after structural validation."""
    validated = _validate_excludes(data)
    if not write_json(EXCLUDES_PATH, validated):
        raise ApiError(500, "excludes_write_failed", "Couldn't save exclusions")
    event_broker.publish("excludes.updated", {})
    return SuccessResponse(success=True)
