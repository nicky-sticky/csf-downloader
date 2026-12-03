from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response

from csf_downloader.services.collection import CollectionManager
from csf_downloader.web.deps import get_collection_mgr, require_api_key
from csf_downloader.web.errors import ApiError
from csf_downloader.web.events import event_broker
from csf_downloader.web.models import AddGameRequest, ArchiveRequest
from csf_downloader.web.routes.v1.helpers import json_with_etag

collection_router = APIRouter(prefix="/collection", tags=["Collection"], dependencies=[Depends(require_api_key)])


@collection_router.get("")
def get_collection(
    request: Request,
    app_id: Annotated[str | None, Query(description="Optional Steam App ID filter")] = None,
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> Response:
    """Return tracked game collection statuses with ETag conditional caching support."""
    data = mgr.status(app_id=app_id) or {}
    return json_with_etag(request, data)


@collection_router.post("/scan")
def scan_collection(mgr: CollectionManager = Depends(get_collection_mgr)) -> dict[str, Any]:
    """Audit local manifest and depot directories to rebuild collection.json synchronously."""
    result = mgr.scan()
    event_broker.publish("collection.updated", {"action": "scan"})
    return result


@collection_router.post("/games", status_code=201)
def add_game_to_collection(
    payload: Annotated[AddGameRequest, Body()],
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> dict[str, Any]:
    """Add a Steam App ID to the monitored collection."""
    result = (
        mgr.add(payload.app_id, app_name=payload.app_name) if payload.app_name is not None else mgr.add(payload.app_id)
    )
    event_broker.publish("collection.updated", {"action": "add", "app_id": payload.app_id})
    return result


@collection_router.delete("/games/{app_id}")
def delete_game_from_collection(
    app_id: str,
    purge: Annotated[bool, Query(description="Permanently wipe files, .archived markers, and tracking.")] = False,
    manifests: Annotated[bool, Query()] = True,
    depots: Annotated[bool, Query()] = True,
    entry: Annotated[bool, Query()] = True,
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> dict[str, Any] | None:
    """Remove or permanently purge a tracked game from collection and disk."""
    try:
        result = (
            mgr.purge(app_id)
            if purge
            else mgr.remove(app_id, manifests=manifests, depots=depots, entry=entry, complete=False)
        )
    except ValueError as e:
        raise ApiError(400, "invalid_collection_operation", str(e))
    event_broker.publish("collection.updated", {"action": "purge" if purge else "remove", "app_id": app_id})
    return result


@collection_router.delete("/games/{app_id}/builds/{build_id}")
def delete_build_from_collection(
    app_id: str,
    build_id: str,
    purge: Annotated[bool, Query(description="Permanently wipe build files, .archived markers, and tracking.")] = False,
    manifests: Annotated[bool, Query()] = True,
    depots: Annotated[bool, Query()] = True,
    entry: Annotated[bool, Query()] = False,
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> dict[str, Any] | None:
    """Remove or permanently purge a specific build for a game."""
    try:
        result = (
            mgr.purge(app_id, build_id=build_id)
            if purge
            else mgr.remove(
                app_id,
                build_id=build_id,
                manifests=manifests,
                depots=depots,
                entry=entry,
                complete=False,
            )
        )
    except ValueError as e:
        raise ApiError(400, "invalid_collection_operation", str(e))
    event_broker.publish(
        "collection.updated",
        {"action": "purge_build" if purge else "remove_build", "app_id": app_id, "build_id": build_id},
    )
    return result


@collection_router.delete("/games/{app_id}/builds/{build_id}/artifacts")
def delete_build_artifacts(
    app_id: str,
    build_id: str,
    manifests: Annotated[bool, Query()] = False,
    depots: Annotated[bool, Query()] = False,
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> dict[str, Any]:
    """Delete unarchived manifest and/or depot payload files for a build while retaining tracking."""
    try:
        result = mgr.delete_artifacts(app_id, build_id, manifests=manifests, depots=depots)
    except ValueError as e:
        raise ApiError(400, "invalid_collection_operation", str(e))
    event_broker.publish(
        "collection.updated",
        {"action": "delete_artifacts", "app_id": app_id, "build_id": build_id},
    )
    return result


@collection_router.post("/games/{app_id}/archive")
def archive_game_artifacts(
    app_id: str,
    payload: Annotated[ArchiveRequest | None, Body()] = None,
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> dict[str, Any]:
    """Write .archived safeguards on manifest and/or depot directories for a game/build."""
    req = payload or ArchiveRequest()
    result = mgr.archive(
        app_id,
        build_id=req.build_id,
        manifests=req.manifests,
        depots=req.depots,
    )
    event_broker.publish(
        "collection.updated",
        {"action": "archive", "app_id": app_id, "build_id": req.build_id},
    )
    return result


@collection_router.delete("/games/{app_id}/archive")
def unarchive_game_artifacts(
    app_id: str,
    build_id: Annotated[str | None, Query()] = None,
    manifests: Annotated[bool, Query()] = True,
    depots: Annotated[bool, Query()] = True,
    mgr: CollectionManager = Depends(get_collection_mgr),
) -> dict[str, Any]:
    """Remove .archived safeguards from manifest and/or depot directories for a game/build."""
    result = mgr.unarchive(
        app_id,
        build_id=build_id,
        manifests=manifests,
        depots=depots,
    )
    event_broker.publish(
        "collection.updated",
        {"action": "unarchive", "app_id": app_id, "build_id": build_id},
    )
    return result
