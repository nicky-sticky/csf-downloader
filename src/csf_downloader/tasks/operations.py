import asyncio
import logging
import os
from collections.abc import Awaitable
from typing import Any

from csf_downloader.core.logger import ACTIVE_JOB_ID
from csf_downloader.services.collection import CollectionManager

logger = logging.getLogger(__name__)


async def _run_with_context(coro: Awaitable[Any], job_id: str | None = None) -> Any:
    """Run a coroutine with the active job ID context set."""
    if job_id is None:
        job_id = ACTIVE_JOB_ID.get()
    if not job_id:
        return await coro

    token = ACTIVE_JOB_ID.set(job_id)
    try:
        return await coro
    finally:
        ACTIVE_JOB_ID.reset(token)


TASK_REGISTRY: dict[str, Any] = {}


def register_task(name: str) -> Any:
    """Decorator to register task functions into TASK_REGISTRY."""

    def decorator(func: Any) -> Any:
        TASK_REGISTRY[name] = func
        return func

    return decorator


# =========================================================================
# 1. Collection & Discovery Tasks
# =========================================================================


@register_task("scan")
def run_scan() -> None:
    """Rebuild collection.json by auditing disk contents."""
    CollectionManager().scan()


@register_task("scan_and_sync")
def run_scan_and_sync(app_id: str | None = None) -> None:
    """Sequentially runs a local disk scan and a Steam PICS update (all apps or single app_id)."""
    mgr = CollectionManager()
    job_id = ACTIVE_JOB_ID.get()

    mgr.scan()

    async def _sync() -> None:
        coro = mgr.update(app_id=app_id) if app_id is not None else mgr.update()
        await _run_with_context(coro, job_id)

    asyncio.run(_sync())


# =========================================================================
# 2. Pipeline Orchestration Tasks
# =========================================================================


@register_task("harvest_manifest")
def run_harvest_manifest(
    app_id: str | None = None,
    missing: bool = False,
    unhealthy: bool = False,
    force: bool = False,
) -> None:
    """Harvest manifests from providers."""
    mgr = CollectionManager()
    job_id = ACTIVE_JOB_ID.get()

    async def _harvest() -> None:
        target = f"App ID: {app_id or 'All'}"
        logger.info(f"Starting manifest harvest for {target} (missing={missing}, unhealthy={unhealthy}, force={force})")
        await _run_with_context(mgr.harvest(app_id=app_id, missing=missing, unhealthy=unhealthy, force=force), job_id)
        logger.info(f"Manifest harvest completed for {target}")

    asyncio.run(_harvest())


@register_task("filter_manifest")
def run_filter_manifest(
    app_id: str | None = None,
    build_id: str | None = None,
    force: bool = False,
) -> None:
    """Filter harvested manifests using game rules and language settings."""
    mgr = CollectionManager()
    job_id = ACTIVE_JOB_ID.get()

    async def _filter() -> None:
        target = f"App ID: {app_id or 'All'}"
        if build_id:
            target += f", Build ID: {build_id}"
        logger.info(f"Starting manifest filter for {target} (force={force})")
        await _run_with_context(mgr.filter(app_id=app_id, build_id=build_id, force=force), job_id)
        logger.info(f"Manifest filter completed for {target}")

    asyncio.run(_filter())


@register_task("download_depot")
def run_download_depot(
    app_id: str | None = None,
    build_id: str | None = None,
    missing: bool = True,
    unhealthy: bool = False,
    force: bool = False,
) -> None:
    """Download depots via DepotDownloader."""
    target = f"App ID: {app_id or 'All'}"
    if build_id:
        target += f", Build ID: {build_id}"
    logger.info(f"Starting depot download for {target} (missing={missing}, unhealthy={unhealthy}, force={force})")
    CollectionManager().download(app_id=app_id, build_id=build_id, missing=missing, unhealthy=unhealthy, force=force)
    logger.info(f"Depot download completed for {target}")


@register_task("verify_depot")
def run_verify_depot(
    app_id: str | None = None,
    build_id: str | None = None,
    downloaded: bool = True,
    unhealthy: bool = False,
    clean: bool = True,
    prune: bool = False,
    force: bool = False,
) -> None:
    """Verify downloaded depots against manifest signatures."""
    target = f"App ID: {app_id or 'All'}"
    if build_id:
        target += f", Build ID: {build_id}"
    logger.info(
        f"Starting depot verification for {target} "
        f"(downloaded={downloaded}, unhealthy={unhealthy}, clean={clean}, prune={prune}, force={force})"
    )
    CollectionManager().verify(
        app_id=app_id,
        build_id=build_id,
        downloaded=downloaded,
        unhealthy=unhealthy,
        clean=clean,
        prune=prune,
        force=force,
    )
    logger.info(f"Depot verification completed for {target}")


@register_task("harvest_and_filter_manifest")
def run_harvest_and_filter_manifest(
    app_id: str | None = None,
    missing: bool = False,
    unhealthy: bool = False,
    force: bool = False,
) -> None:
    """Run the harvest-and-filter pipeline."""
    mgr = CollectionManager()
    job_id = ACTIVE_JOB_ID.get()

    async def _pipeline() -> None:
        target = f"App ID: {app_id or 'All'}"
        logger.info(
            f"Starting harvest and filter pipeline for {target} "
            f"(missing={missing}, unhealthy={unhealthy}, force={force})"
        )
        await _run_with_context(mgr.harvest(app_id=app_id, missing=missing, unhealthy=unhealthy, force=force), job_id)
        await _run_with_context(mgr.filter(app_id=app_id, force=force), job_id)
        logger.info(f"Harvest and filter pipeline completed for {target}")

    asyncio.run(_pipeline())


@register_task("download_and_verify_depot")
def run_download_and_verify_depot(
    app_id: str | None = None,
    missing: bool = True,
    unhealthy: bool = False,
    force: bool = False,
    clean: bool = True,
) -> None:
    """Run the download-and-verify pipeline."""
    mgr = CollectionManager()
    target = f"App ID: {app_id or 'All'}"
    logger.info(
        f"Starting download and verify pipeline for {target} "
        f"(missing={missing}, unhealthy={unhealthy}, force={force}, clean={clean})"
    )
    mgr.download(app_id=app_id, missing=missing, unhealthy=unhealthy, force=force)
    mgr.verify(app_id=app_id, downloaded=True, unhealthy=unhealthy, clean=clean, prune=True, force=force)
    logger.info(f"Download and verify pipeline completed for {target}")


# =========================================================================
# 3. Retention & Archiving Tasks
# =========================================================================


@register_task("clean_collection")
def run_clean_collection(
    app_id: str | None = None,
    clean_after: int | None = None,
    purge_after: int | None = None,
    build_id: str | None = None,
) -> None:
    """Archive old manifests and delete old depots beyond the newest N healthy builds, or clean/purge old builds."""
    target = f"App ID: {app_id or 'All'}"
    if clean_after is None:
        clean_after = int(os.getenv("CLEAN_BUILDS_AFTER", "1"))
    if purge_after is None:
        purge_after = int(os.getenv("PURGE_BUILDS_AFTER", "0"))

    if build_id:
        target += f", Build ID: {build_id}"
        logger.info(f"Starting clean operation for {target}")
        res = CollectionManager().clean(app_id=app_id, build_id=build_id)
    else:
        logger.info(f"Starting clean operation for {target} (clean_after={clean_after}, purge_after={purge_after})")
        res = CollectionManager().clean(app_id=app_id, clean_after=clean_after, purge_after=purge_after)

    archived = res.get("manifests_archived", 0)
    deleted = res.get("depots_deleted", 0)
    purged = res.get("builds_purged", 0)
    games = res.get("games", 0)
    logger.info(
        f"Clean operation completed for {target}: archived {archived} manifest(s), "
        f"deleted {deleted} depot set(s), permanently purged {purged} build(s) across {games} game(s)"
    )
