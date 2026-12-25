import logging
from pathlib import Path
from typing import Any

from csf_downloader.core import helpers
from csf_downloader.core.helpers import (
    get_game_build_dir,
    get_manifest_build_dir,
)
from csf_downloader.services.collection.helpers import (
    STATUS_DOWNLOADED,
    STATUS_ERROR,
    STATUS_HEALTHY,
    STATUS_UNHEALTHY,
    archived_blocked,
    get_depot_state,
    get_manifest_state,
    manifest_unhealthy_msg,
)
from csf_downloader.services.depot_downloader import DepotDownloader
from csf_downloader.services.depot_verifier import DepotVerifier
from csf_downloader.services.manifest_harvester import ManifestHarvester

logger = logging.getLogger("csf_downloader.services.collection")


class PipelineMixin:
    """Provides pipeline execution: harvest, filter, download, verify, and pull."""

    harvester: ManifestHarvester
    downloader: DepotDownloader
    verifier: DepotVerifier
    manifest_dir: Path
    depot_dir: Path

    async def harvest(
        self,
        app_id: str | None = None,
        source: str = "all",
        missing: bool = False,
        unhealthy: bool = False,
        filters: dict[str, Any] | None = None,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """Harvest manifests from providers (download only, no auto-filtering)."""
        app_id = str(app_id) if app_id is not None else None
        logger.info(f"Starting manifest harvest (appid={app_id}, missing={missing}, unhealthy={unhealthy})")

        targets = self._get_build_targets(
            app_id=app_id,
            missing=missing,
            unhealthy=unhealthy,
            context="harvest",
            force=force,
        )

        res = []
        for game_key, cfg, _ in targets:
            a_id = cfg.get("app_id")
            app_name = cfg.get("app_name") or "Unknown"

            b_id = self._resolve_buildid(a_id)
            if not b_id:
                logger.warning(f"Could not resolve latest Build ID for {app_name} ({a_id}). Skipping")
                continue

            if get_manifest_state(cfg.get("builds", {}).get(b_id, {})).get("archived"):
                logger.info(f"Skipping {app_name} ({a_id}) build {b_id}: manifest archived - unarchive to harvest")
                continue

            harvest_res = await self.harvester.harvest(
                a_id,
                b_id,
                app_name,
                source=source,
                filters=filters,
                force=force,
            )

            is_success = bool(harvest_res.get("success"))
            status = "success" if is_success else STATUS_ERROR
            target_bid = harvest_res.get("build_id") or b_id
            target_name = harvest_res.get("app_name") or app_name

            if is_success:
                m_dir = Path(
                    harvest_res.get("manifest_build_dir")
                    or get_manifest_build_dir(a_id, target_name, target_bid, root_dir=self.manifest_dir)
                )
                (m_dir / "discovery.log").unlink(missing_ok=True)
                (m_dir / "discovery.log.lock").unlink(missing_ok=True)

            self._log_to_collected(
                a_id,
                target_bid,
                target_name,
                game_key=game_key,
                manifests={
                    "harvested": True
                    if is_success
                    else get_manifest_state(cfg.get("builds", {}).get(b_id, {})).get("harvested", False),
                    "healthy": None
                    if is_success
                    else get_manifest_state(cfg.get("builds", {}).get(b_id, {})).get("healthy"),
                },
            )
            res.append(
                {
                    "key": game_key,
                    "app_id": a_id,
                    "status": status,
                    "build_id": b_id,
                }
            )

        self._print_summary(res)
        return res

    async def filter(
        self,
        app_id: str | None = None,
        build_id: str | None = None,
        harvested: bool = False,
        unhealthy: bool = False,
        filters: dict[str, Any] | None = None,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """Re-filter cached manifest data and regenerate deployment artifacts."""
        app_id = str(app_id) if app_id is not None else None
        build_id = str(build_id) if build_id is not None else None
        if build_id and not app_id:
            raise ValueError("Build ID can only be specified when App ID is provided.")

        logger.info(f"Starting manifest filter (appid={app_id}, harvested={harvested}, unhealthy={unhealthy})")

        targets = self._get_build_targets(
            app_id=app_id,
            build_id=build_id,
            harvested=harvested,
            unhealthy=unhealthy,
            context="filter",
            force=force,
        )

        res = []
        for game_key, entry, b_id in targets:
            a_id = entry.get("app_id")
            app_name = entry.get("app_name")

            logger.info(f"Filtering manifests for {app_name} ({a_id}), Build ID: {b_id}")
            refilter_res = await self.harvester.filter(
                a_id,
                b_id,
                app_name,
                filters=filters,
                force=force,
            )

            is_healthy = bool(refilter_res.get("healthy", False))
            status = STATUS_HEALTHY if is_healthy else STATUS_UNHEALTHY

            self._log_to_collected(
                a_id,
                b_id,
                app_name,
                game_key=game_key,
                manifests={"healthy": is_healthy, "harvested": True},
            )

            res.append(
                {
                    "key": game_key,
                    "app_id": a_id,
                    "status": status,
                    "build_id": b_id,
                }
            )

        self._print_summary(res)
        return res

    def download(
        self,
        app_id: str | None = None,
        build_id: str | None = None,
        missing: bool = False,
        unhealthy: bool = False,
        max_downloads: int = 4,
        force: bool = False,
        validate: bool = False,
    ) -> list[dict[str, Any]]:
        """Trigger DepotDownloader for selected builds."""
        app_id = str(app_id) if app_id is not None else None
        build_id = str(build_id) if build_id is not None else None
        if build_id and not app_id:
            raise ValueError("Build ID can only be specified when App ID is provided.")

        logger.info(f"Starting asset downloads (appid={app_id}, missing={missing}, unhealthy={unhealthy})")

        targets = self._get_build_targets(
            app_id=app_id,
            build_id=build_id,
            missing=missing,
            unhealthy=unhealthy,
            context="download",
            force=force,
        )

        if not targets:
            logger.info("No targets pending download")
            return []

        res = []
        for game_key, cfg, b_id in targets:
            a_id = cfg.get("app_id")
            app_name = cfg.get("app_name")
            state = cfg.get("builds", {}).get(b_id, {})

            m_state = get_manifest_state(state)
            if not m_state.get("harvested"):
                logger.warning(
                    f"Skipping {app_name} ({a_id}), Build ID: {b_id} -> Manifests missing (harvest manifests first)"
                )
                continue

            if get_depot_state(state).get("archived"):
                logger.info(f"Skipping {app_name} ({a_id}) build {b_id}: depots archived - unarchive to download")
                continue

            if not m_state.get("healthy"):
                if not force:
                    logger.warning(manifest_unhealthy_msg(app_name, a_id, b_id))
                    continue
                logger.warning(
                    f"Manifests are unhealthy for {app_name} ({a_id}), Build ID: {b_id}, "
                    f"but force=True specified. Proceeding with depot download."
                )

            # Pure download mode by default (no -validate) to prevent network mount hangs.
            # DepotVerifier is used to detect and clean corrupted files.
            should_validate = validate

            download_res = self.downloader.download(
                a_id,
                b_id,
                app_name,
                max_downloads=max_downloads,
                force=force,
                validate=should_validate,
            )

            is_success = (
                bool(download_res.get("success", False)) if isinstance(download_res, dict) else bool(download_res)
            )
            status = STATUS_DOWNLOADED if is_success else STATUS_ERROR

            if is_success:
                b_dir = Path(get_game_build_dir(a_id, app_name, b_id, root_dir=self.depot_dir))
                (b_dir / "verification.log").unlink(missing_ok=True)
                (b_dir / "verification.log.lock").unlink(missing_ok=True)

            self._log_to_collected(
                a_id,
                b_id,
                app_name,
                game_key=game_key,
                depots={"downloaded": is_success, "healthy": None} if is_success else {"downloaded": False},
            )

            res.append(
                {
                    "key": game_key,
                    "app_id": a_id,
                    "status": status,
                    "build_id": b_id,
                }
            )

        self._print_summary(res)
        return res

    def verify(
        self,
        app_id: str | None = None,
        build_id: str | None = None,
        downloaded: bool = False,
        unhealthy: bool = False,
        clean: bool = False,
        prune: bool = False,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """Trigger verification for selected builds."""
        app_id = str(app_id) if app_id is not None else None
        build_id = str(build_id) if build_id is not None else None
        if build_id and not app_id:
            raise ValueError("Build ID can only be specified when App ID is provided.")

        logger.info(f"Starting asset verification (appid={app_id}, downloaded={downloaded}, unhealthy={unhealthy})")

        targets = self._get_build_targets(
            app_id=app_id,
            build_id=build_id,
            downloaded=downloaded,
            unhealthy=unhealthy,
            context="verify",
            force=force,
        )

        if not targets:
            logger.info("No targets pending verification")
            return []

        res = []
        for game_key, cfg, b_id in targets:
            a_id = cfg.get("app_id")
            app_name = cfg.get("app_name")
            state = cfg.get("builds", {}).get(b_id, {})

            if not get_depot_state(state).get("downloaded"):
                logger.info(f"Skipping {app_name} ({a_id}), Build ID: {b_id} -> Depots not downloaded")
                continue

            m_state = get_manifest_state(state)
            if not m_state.get("harvested"):
                logger.warning(
                    f"Skipping {app_name} ({a_id}), Build ID: {b_id} -> Manifests missing (harvest manifests first)"
                )
                continue

            if not m_state.get("healthy"):
                if not force:
                    logger.warning(manifest_unhealthy_msg(app_name, a_id, b_id))
                    continue
                logger.warning(
                    f"Manifests are unhealthy for {app_name} ({a_id}), Build ID: {b_id}, "
                    f"but force=True specified. Proceeding with depot verification."
                )

            manifest_build_dir = get_manifest_build_dir(a_id, app_name, b_id, root_dir=self.manifest_dir)
            game_build_dir = get_game_build_dir(a_id, app_name, b_id, root_dir=self.depot_dir)

            verify_res = self.verifier.verify(
                a_id,
                b_id,
                app_name,
                manifest_build_dir,
                game_build_dir,
                clean=clean,
                prune=prune,
                force=force,
            )

            is_healthy = verify_res["is_healthy"]
            log_fn = logger.info if is_healthy else logger.error
            outcome = "PASSED" if is_healthy else "FAILED"
            log_fn(f"Integrity check {outcome} for {app_name} ({a_id}), Build ID: {b_id}")

            self._log_to_collected(
                a_id,
                b_id,
                app_name,
                game_key=game_key,
                depots={"healthy": is_healthy},
            )
            res.append(
                {
                    "key": game_key,
                    "app_id": a_id,
                    "status": STATUS_HEALTHY if is_healthy else STATUS_UNHEALTHY,
                    "build_id": b_id,
                }
            )

        self._print_summary(res)
        return res

    async def pull(
        self,
        app_id: str | None = None,
        source: str = "all",
        missing: bool = False,
        unhealthy: bool = False,
        filters: dict[str, Any] | None = None,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """Run the full pipeline: update -> harvest -> download -> verify."""
        app_id = str(app_id) if app_id is not None else None
        logger.info(f"Starting full 'pull' pipeline (appid={app_id}, missing={missing}, unhealthy={unhealthy})")

        update_res = await self.update(app_id=app_id, missing=missing, unhealthy=unhealthy)
        harvest_res = await self.harvest(
            app_id=app_id,
            source=source,
            missing=missing,
            unhealthy=unhealthy,
            filters=filters,
            force=force,
        )
        filter_res = await self.filter(
            app_id=app_id,
            filters=filters,
            force=force,
        )
        download_res = self.download(
            app_id=app_id,
            missing=missing,
            unhealthy=unhealthy,
            force=force,
        )
        verify_res = self.verify(
            app_id=app_id,
            downloaded=True,
            force=force,
        )

        return update_res + harvest_res + filter_res + download_res + verify_res

    def _resolve_buildid(self, app_id: str, build_id: str | None = None) -> str | None:
        """Return the target build_id, resolving from Steam if needed."""
        if build_id:
            return str(build_id)

        p_info = helpers.get_steam_product_info(app_id, build_id=None)
        return str(p_info["buildid"]) if p_info else None

    def _get_build_targets(
        self,
        app_id: str | None = None,
        build_id: str | None = None,
        missing: bool = False,
        harvested: bool = False,
        downloaded: bool = False,
        unhealthy: bool = False,
        force: bool = False,
        context: str = "",
    ) -> list[tuple[str, dict[str, Any], str | None]]:
        """Authoritative target resolver based on Lifecycle Matrix."""
        targets = self._get_targets(app_id=app_id)
        res = []

        pred_missing = {
            "harvest": lambda s: not get_manifest_state(s).get("harvested"),
            "download": lambda s: not get_depot_state(s).get("downloaded"),
        }
        pred_harvested = {
            "filter": lambda s: (
                get_manifest_state(s).get("harvested") is True and get_manifest_state(s).get("healthy") is None
            ),
        }
        pred_downloaded = {
            "verify": lambda s: (
                get_depot_state(s).get("downloaded") is True and get_depot_state(s).get("healthy") is None
            ),
        }
        pred_unhealthy = {
            "harvest": lambda s: get_manifest_state(s).get("healthy") is False,
            "filter": lambda s: get_manifest_state(s).get("healthy") is False,
            "download": lambda s: get_depot_state(s).get("healthy") is False,
            "verify": lambda s: get_depot_state(s).get("healthy") is False,
        }

        for game_key, cfg in targets.items():
            builds = cfg.get("builds", {})

            # 1. New game check
            if context == "harvest" and not builds:
                res.append((game_key, cfg, None))
                continue

            sorted_bids = sorted(builds, key=lambda b: int(b) if str(b).isdigit() else 0)

            if build_id:
                targets_to_check = [str(build_id)] if (str(build_id) in builds or force) else []
            else:
                # Bulk and scheduled operations without an explicit build_id strictly target the current (latest) build
                targets_to_check = [sorted_bids[-1]] if sorted_bids else []

            for b_id in targets_to_check:
                state = builds.get(b_id, {})

                if build_id:
                    keep = b_id == str(build_id)
                elif force:
                    keep = True
                elif missing or harvested or downloaded or unhealthy:
                    keep = (
                        (missing and pred_missing.get(context, lambda s: False)(state))
                        or (harvested and pred_harvested.get(context, lambda s: False)(state))
                        or (downloaded and pred_downloaded.get(context, lambda s: False)(state))
                        or (unhealthy and pred_unhealthy.get(context, lambda s: False)(state))
                    )
                else:
                    if context == "harvest":
                        keep = pred_missing["harvest"](state) or pred_unhealthy["harvest"](state)
                    elif context == "filter":
                        keep = pred_harvested["filter"](state) or pred_unhealthy["filter"](state)
                    elif context == "download":
                        keep = pred_missing["download"](state) or pred_unhealthy["download"](state)
                    elif context == "verify":
                        keep = pred_downloaded["verify"](state) or pred_unhealthy["verify"](state)
                    else:
                        keep = True

                if keep:
                    # Bulk (non build-targeted) jobs never act on archived dimensions.
                    if build_id is None and archived_blocked(context, state):
                        continue
                    res.append((game_key, cfg, b_id))

        return res
