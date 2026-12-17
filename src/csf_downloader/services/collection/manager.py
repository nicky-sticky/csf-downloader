import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from csf_downloader.core import config, helpers, utils
from csf_downloader.core.helpers import (
    get_game_app_dir,
    get_game_build_dir,
    get_game_key,
    get_manifest_app_dir,
    get_manifest_build_dir,
    is_protected,
)
from csf_downloader.models import BuildState, CollectionEntry
from csf_downloader.services.collection.discovery import DiscoveryMixin
from csf_downloader.services.collection.helpers import (
    STATUS_ERROR,
    clean_payload_dir,
    get_depot_state,
    get_manifest_state,
    init_build_state,
    print_summary,
    safe_rmtree,
)
from csf_downloader.services.collection.pipeline import PipelineMixin
from csf_downloader.services.collection.retention import RetentionMixin
from csf_downloader.services.depot_downloader import DepotDownloader
from csf_downloader.services.depot_verifier import DepotVerifier
from csf_downloader.services.manifest_harvester import ManifestHarvester

logger = logging.getLogger(__name__)


class CollectionManager(DiscoveryMixin, PipelineMixin, RetentionMixin):
    """
    Manages the tracked Steam game collection and its history.
    Owns the collection.json state file and coordinates discovery, pipeline,
    and retention operations across modular mixins.
    Attributes:
        collected_file: Path to state database.
        verbose: Whether to log summary tables.
    """

    def __init__(
        self,
        collected_file: str | Path = "collection.json",
        manifest_dir: str | Path | None = None,
        depot_dir: str | Path | None = None,
        verbose: bool = True,
    ) -> None:
        self.collected_file = collected_file
        self.manifest_dir = Path(manifest_dir or config.settings.harvested_manifest_dir)
        self.depot_dir = Path(depot_dir or config.settings.depot_download_dir)
        self.verbose = verbose
        self._current_session: dict[str, Any] | None = None

        self.harvester = ManifestHarvester(manifest_dir=self.manifest_dir)
        self.downloader = DepotDownloader(manifest_dir=self.manifest_dir, depot_dir=self.depot_dir)
        self.verifier = DepotVerifier()

    def reload_credentials(self) -> None:
        """Reload credentials across attached service instances."""
        if hasattr(self, "harvester") and self.harvester:
            self.harvester.reload_credentials()

    @contextmanager
    def bulk_update(self) -> Iterator[None]:
        """
        Context manager to perform multi-record writes in-memory, flushing to disk
        exactly once upon exit under a cross-process file lock.
        """
        lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
        with lock:
            self._current_session = utils.read_json(self.collected_file)
            try:
                yield
            finally:
                utils.write_json(self.collected_file, self._current_session)
                self._current_session = None

    def add(self, app_id: str, app_name: str | None = None) -> dict[str, Any]:
        """
        Add a Steam App ID to the monitored collection.
        Args:
            app_id: Steam App ID.
            app_name: Steam App Name.
        Returns:
            True if successful.
        """
        app_id = str(app_id)
        p_info = helpers.get_steam_product_info(app_id, build_id=None)

        app_name = app_name or (p_info.get("appname") if p_info else None) or f"appid_{app_id}"
        logger.info(f"Adding App ID {app_id} ('{app_name}') to collection")
        game_key = get_game_key(app_name, app_id)

        lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
        with lock:
            data = utils.read_json(self.collected_file)
            entry = data.setdefault(game_key, {"app_id": app_id, "app_name": app_name, "builds": {}})
            entry["app_name"] = app_name
            entry["app_id"] = app_id
            utils.write_json(self.collected_file, data)
        logger.info(f"Successfully added {app_name} to collection")
        return {"success": True, "app_id": app_id, "app_name": app_name}

    async def update(
        self,
        app_id: str | None = None,
        missing: bool = False,
        unhealthy: bool = False,
    ) -> list[dict[str, Any]]:
        """
        Poll Steam PICS for new builds and register them.
        Args:
            app_id: Specific App ID (primary filter).
            missing: Target missing builds.
            unhealthy: Target unhealthy builds.
        Returns:
            Check result dicts for each game processed.
        """
        app_id = str(app_id) if app_id is not None else None
        logger.info(
            f"Starting collection update (appid={app_id}, missing={missing}, "
            f"unhealthy={unhealthy}, all={app_id is None})"
        )

        targets = self._get_targets(app_id=app_id)
        if not targets:
            return []

        appids = [cfg.get("app_id") for cfg in targets.values() if cfg.get("app_id")]
        batch_info = helpers.get_steam_product_info_multi(appids) if appids else {}

        with self.bulk_update():
            res = [
                self._check_build(game_key, cfg, p_info=batch_info.get(str(cfg.get("app_id"))))
                for game_key, cfg in targets.items()
            ]
        self._print_summary(res)
        logger.info(f"Collection update complete. Synced {len(res)} games successfully.")
        return res

    def delete_artifacts(
        self,
        app_id: str,
        build_id: str,
        manifests: bool = False,
        depots: bool = False,
    ) -> dict[str, Any]:
        """
        Delete manifest and/or depot payload files for a specific build,
        preserving any .archived markers and keeping the build in collection.json.
        """
        app_id = str(app_id)
        build_id = str(build_id)
        if not app_id or not build_id:
            raise ValueError("app_id and build_id are required to delete artifacts")

        targets = self._get_targets(app_id=app_id)
        if not targets:
            raise ValueError(f"Game with App ID {app_id} not found in collection")

        game_key, cfg = next(iter(targets.items()))
        app_name = cfg.get("app_name") or f"appid_{app_id}"

        if manifests:
            m_dir = Path(get_manifest_build_dir(app_id, app_name, build_id, root_dir=self.manifest_dir))
            if m_dir.is_dir():
                logger.info(
                    f"Deleting manifest payload files: {m_dir} for {app_name} ({app_id}), Build ID: {build_id}..."
                )
                clean_payload_dir(m_dir, preserve_archived=True)
                logger.info(f"Deleted manifest payload files for {app_name} ({app_id}), Build ID: {build_id}")

        if depots:
            d_dir = Path(get_game_build_dir(app_id, app_name, build_id, root_dir=self.depot_dir))
            if d_dir.is_dir():
                logger.info(f"Deleting depot payload files: {d_dir} for {app_name} ({app_id}), Build ID: {build_id}...")
                clean_payload_dir(d_dir, preserve_archived=True)
                logger.info(f"Deleted depot payload files for {app_name} ({app_id}), Build ID: {build_id}")

        lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
        with lock:
            data = utils.read_json(self.collected_file) or {}
            entry = data.get(game_key)
            if entry and "builds" in entry:
                b_state = entry["builds"].get(str(build_id))
                if b_state is not None:
                    if manifests:
                        m_dir = Path(get_manifest_build_dir(app_id, app_name, build_id, root_dir=self.manifest_dir))
                        m_dict = b_state.setdefault("manifests", {})
                        m_dict["harvested"] = False
                        m_dict["healthy"] = None
                        m_dict["archived"] = is_protected(m_dir) if m_dir.is_dir() else None
                    if depots:
                        d_dir = Path(get_game_build_dir(app_id, app_name, build_id, root_dir=self.depot_dir))
                        d_dict = b_state.setdefault("depots", {})
                        d_dict["downloaded"] = False
                        d_dict["healthy"] = None
                        d_dict["archived"] = is_protected(d_dir) if d_dir.is_dir() else None
            utils.write_json(self.collected_file, data)

        return {"success": True, "app_id": app_id, "build_id": build_id, "manifests": manifests, "depots": depots}

    def purge(
        self,
        app_id: str,
        build_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Permanently purge disk directories (manifests, depots, and .archived markers)
        and remove tracking from collection.json.
        - If build_id is provided: purges that specific build.
        - If build_id is None: purges all builds and removes the entire game.
        """
        app_id = str(app_id)
        build_id = str(build_id) if build_id is not None else None
        if not app_id:
            raise ValueError("app_id is required to purge")

        targets = self._get_targets(app_id=app_id)
        if not targets:
            raise ValueError(f"Game with App ID {app_id} not found in collection")

        for game_key, cfg in targets.items():
            app_name = cfg.get("app_name") or f"appid_{app_id}"

            if build_id:
                logger.info(f"Purging Build ID {build_id} for {app_name} ({app_id})...")
                m_dir = Path(get_manifest_build_dir(app_id, app_name, build_id, root_dir=self.manifest_dir))
                if m_dir.is_dir():
                    logger.info(f"Deleting manifest build directory: {m_dir}...")
                    safe_rmtree(m_dir)

                app_m_dir = Path(get_manifest_app_dir(app_id, app_name, root_dir=self.manifest_dir))
                if app_m_dir.is_dir():
                    try:
                        if not any(app_m_dir.iterdir()):
                            app_m_dir.rmdir()
                    except OSError:
                        pass

                d_dir = Path(get_game_build_dir(app_id, app_name, build_id, root_dir=self.depot_dir))
                if d_dir.is_dir():
                    logger.info(f"Deleting depot build directory: {d_dir}...")
                    safe_rmtree(d_dir)

                app_d_dir = Path(get_game_app_dir(app_id, app_name, root_dir=self.depot_dir))
                if app_d_dir.is_dir():
                    try:
                        if not any(app_d_dir.iterdir()):
                            app_d_dir.rmdir()
                    except OSError:
                        pass

                lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
                with lock:
                    data = utils.read_json(self.collected_file) or {}
                    entry = data.get(game_key)
                    if entry and "builds" in entry:
                        entry["builds"].pop(str(build_id), None)
                    utils.write_json(self.collected_file, data)
                logger.info(f"Successfully purged Build ID {build_id} for {app_name} ({app_id})")
            else:
                logger.info(f"Purging entire game {app_name} ({app_id})...")
                app_m_dir = Path(get_manifest_app_dir(app_id, app_name, root_dir=self.manifest_dir))
                if app_m_dir.is_dir():
                    logger.info(f"Deleting entire manifest directory: {app_m_dir}...")
                    safe_rmtree(app_m_dir)

                app_d_dir = Path(get_game_app_dir(app_id, app_name, root_dir=self.depot_dir))
                if app_d_dir.is_dir():
                    logger.info(f"Deleting entire depot directory: {app_d_dir}...")
                    safe_rmtree(app_d_dir)

                lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
                with lock:
                    data = utils.read_json(self.collected_file) or {}
                    data.pop(game_key, None)
                    utils.write_json(self.collected_file, data)
                logger.info(f"Successfully purged game {app_name} ({app_id}) from collection")

        return {"success": True, "app_id": app_id, "build_id": build_id}

    def remove(
        self,
        app_id: str | None = None,
        build_id: str | None = None,
        keep: int | None = None,
        manifests: bool = True,
        depots: bool = True,
        entry: bool = True,
        complete: bool = False,
    ) -> dict[str, Any] | None:
        """Remove manifests, depots, or collection entries for a specific App ID."""
        app_id = str(app_id) if app_id is not None else None
        build_id = str(build_id) if build_id is not None else None
        if build_id and not app_id:
            raise ValueError("Build ID can only be specified when App ID is provided.")

        if complete:
            manifests = depots = entry = True

        targets = self._get_targets(app_id=app_id)
        if not targets:
            logger.error(f"No game with App ID {app_id} found in collection")
            return None

        for game_key, cfg in targets.items():
            app_name = cfg.get("app_name") or "Unknown"
            a_id = cfg.get("app_id")
            logger.info(f"Starting removal for {app_name}...")

            build_ids = list(cfg.get("builds", {}).keys())

            def _build_sort_key(b_id: str) -> int:
                return int(b_id) if b_id.isdigit() else 0

            if keep is not None:
                builds_map = cfg.get("builds", {})
                depot_healthy = sorted(
                    (b_id for b_id, state in builds_map.items() if get_depot_state(state).get("healthy") is True),
                    key=_build_sort_key,
                    reverse=True,
                )
                if not depot_healthy:
                    logger.info(f"Skipping {app_name} ({a_id}) -> no depot-healthy builds to establish keep horizon")
                    continue
                horizon = _build_sort_key(depot_healthy[:keep][-1])

                target_builds = [
                    b_id
                    for b_id, state in builds_map.items()
                    if _build_sort_key(b_id) < horizon
                    and get_depot_state(state).get("downloaded") is True
                    and not (
                        get_manifest_state(state).get("healthy") is True
                        and get_depot_state(state).get("healthy") is not True
                    )
                ]
            elif build_id:
                target_builds = [str(build_id)]
            else:
                target_builds = build_ids

            if manifests:
                any_manifest_skipped = False
                for b_id in target_builds:
                    m_dir = get_manifest_build_dir(a_id, app_name, b_id, root_dir=self.manifest_dir)
                    if is_protected(m_dir):
                        if not entry and build_id:
                            raise ValueError(
                                f"Manifests for build {b_id} are archived (.archived). Unarchive before deleting."
                            )
                        logger.info(f"Skipping manifest build deletion for {app_name} ({b_id}) -> .archived found")
                        any_manifest_skipped = True
                    else:
                        if m_dir.is_dir():
                            logger.info(
                                f"Deleting manifest directory: {m_dir} for {app_name} ({a_id}), Build ID: {b_id}..."
                            )
                            safe_rmtree(m_dir)
                            logger.info(f"Deleted manifest directory for {app_name} ({a_id}), Build ID: {b_id}")

                if not build_id and keep is None and not any_manifest_skipped:
                    app_m_dir = get_manifest_app_dir(a_id, app_name, root_dir=self.manifest_dir)
                    if app_m_dir.is_dir():
                        logger.info(f"Deleting app manifest directory: {app_m_dir} for {app_name} ({a_id})...")
                        safe_rmtree(app_m_dir)
                        logger.info(f"Deleted app manifest directory for {app_name} ({a_id})")
                elif any_manifest_skipped:
                    logger.info(f"Preserving manifest app directory for {app_name} due to protected builds")

            if depots:
                any_depot_skipped = False
                for b_id in target_builds:
                    d_dir = get_game_build_dir(a_id, app_name, b_id, root_dir=self.depot_dir)
                    if is_protected(d_dir):
                        if not entry and build_id:
                            raise ValueError(
                                f"Depots for build {b_id} are archived (.archived). Unarchive before deleting."
                            )
                        logger.info(f"Skipping depot build deletion for {app_name} ({b_id}) -> .archived found")
                        any_depot_skipped = True
                    else:
                        if d_dir.is_dir():
                            logger.info(
                                f"Deleting depot directory: {d_dir} for {app_name} ({a_id}), Build ID: {b_id}..."
                            )
                            safe_rmtree(d_dir)
                            logger.info(f"Deleted depot directory for {app_name} ({a_id}), Build ID: {b_id}")

                if not build_id and keep is None and not any_depot_skipped:
                    app_d_dir = get_game_app_dir(a_id, app_name, root_dir=self.depot_dir)
                    if app_d_dir.is_dir():
                        logger.info(f"Deleting app depot directory: {app_d_dir} for {app_name} ({a_id})...")
                        safe_rmtree(app_d_dir)
                        logger.info(f"Deleted app depot directory for {app_name} ({a_id})")
                elif any_depot_skipped:
                    logger.info(f"Preserving depot app directory for {app_name} due to protected builds")

            if entry:
                lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
                with lock:
                    data = utils.read_json(self.collected_file)
                    game_entry = data.get(game_key)
                    if game_entry:
                        builds = game_entry.get("builds", {})
                        for b_id in target_builds:
                            builds.pop(str(b_id), None)
                            logger.info(f"Removed build {b_id} from {app_name} ({a_id})")

                        if keep is None and build_id is None:
                            data.pop(game_key, None)
                            logger.info(f"Removed {app_name} from {self.collected_file}")

                    utils.write_json(self.collected_file, data)
            elif manifests or depots:
                lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
                with lock:
                    data = utils.read_json(self.collected_file)
                    game_entry = data.get(game_key)
                    if game_entry:
                        builds = game_entry.get("builds", {})
                        for b_id in target_builds:
                            b_state = builds.get(str(b_id))
                            if b_state is not None:
                                if manifests:
                                    m_dict = b_state.setdefault("manifests", {})
                                    m_dict["harvested"] = False
                                    m_dict["healthy"] = None
                                    m_dict["archived"] = None
                                if depots:
                                    d_dict = b_state.setdefault("depots", {})
                                    d_dict["downloaded"] = False
                                    d_dict["healthy"] = None
                                    d_dict["archived"] = None
                    utils.write_json(self.collected_file, data)

        return {"success": True, "app_id": app_id, "build_id": build_id}

    def get_game_entry(self, app_id: str) -> tuple[str | None, dict[str, Any] | None]:
        """Look up a game in collection.json by App ID, returning (game_key, entry) or (None, None)."""
        app_id = str(app_id)
        lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
        with lock:
            data = utils.read_json(self.collected_file) or {}
            for key, entry in data.items():
                if str(entry.get("app_id")) == app_id:
                    return key, entry
        return None, None

    def _check_build(
        self,
        game_key: str,
        cfg: dict[str, Any],
        p_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Poll Steam for an app's current build, adding it if new."""
        a_id = cfg.get("app_id")
        app_name = cfg.get("app_name")
        res = {
            "key": game_key,
            "app_id": a_id,
            "status": "up-to-date",
            "build_id": None,
        }

        if not p_info:
            p_info = helpers.get_steam_product_info(a_id, build_id=None)

        if not p_info:
            logger.warning(f"Could not fetch product info for {app_name} ({a_id})")
            res["status"] = STATUS_ERROR
            return res

        curr_bid = str(p_info.get("buildid", ""))
        res["build_id"] = curr_bid
        if not curr_bid:
            res["status"] = STATUS_ERROR
            return res

        p_name = p_info.get("appname")
        if p_name and cfg.get("app_name") in (None, "Unnamed", "Unknown", f"appid_{a_id}"):
            cfg["app_name"] = p_name
            app_name = p_name

        builds = cfg.setdefault("builds", {})
        if curr_bid not in builds:
            logger.info(f"Discovered new build for {app_name} ({a_id}): {curr_bid}")
            self._log_to_collected(a_id, curr_bid, app_name, game_key=game_key)
            res["status"] = "new-build"

        return res

    def _persist_build_state(self, game_key: str, updates: dict[str, dict[str, Any]]) -> None:
        """Merge per-build state updates into a game entry and persist."""

        def _apply(data: dict[str, Any]) -> None:
            entry = data.get(game_key)
            if not entry:
                return
            builds = entry.setdefault("builds", {})
            for b_id, state in updates.items():
                target = builds.get(str(b_id))
                if target is not None:
                    if "manifests" in state and isinstance(state["manifests"], dict):
                        target.setdefault("manifests", {}).update(state["manifests"])
                    if "depots" in state and isinstance(state["depots"], dict):
                        target.setdefault("depots", {}).update(state["depots"])
                    for k, v in state.items():
                        if k not in ("manifests", "depots"):
                            target[k] = v

        if self._current_session is not None:
            _apply(self._current_session)
            return
        lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
        with lock:
            data = utils.read_json(self.collected_file) or {}
            _apply(data)
            utils.write_json(self.collected_file, data)

    @staticmethod
    def _to_str(val: Any) -> str | None:
        """Standardize any ID to str, honoring None."""
        return str(val) if val is not None else None

    def _get_targets(self, app_id: str | None = None) -> dict[str, CollectionEntry]:
        """Load collection and filter by app_id if specified."""
        data = self._current_session or utils.read_json(self.collected_file) or {}
        if not app_id:
            return data
        target = str(app_id)
        return {k: v for k, v in data.items() if isinstance(v, dict) and str(v.get("app_id")) == target}

    def _get_or_create_entry(
        self,
        collection: dict[str, Any],
        app_id: str,
        app_name: str,
    ) -> dict[str, Any]:
        """Return the collection entry for this app, creating it if absent."""
        app_id_str = str(app_id)
        for existing_entry in collection.values():
            if isinstance(existing_entry, dict) and str(existing_entry.get("app_id")) == app_id_str:
                if (
                    app_name
                    and app_name.lower() not in ("unnamed", "unknown", f"appid_{app_id_str}".lower())
                    and existing_entry.get("app_name") in (None, "Unnamed", "Unknown", f"appid_{app_id_str}")
                ):
                    existing_entry["app_name"] = app_name
                return existing_entry

        key = get_game_key(app_name, app_id)
        return collection.setdefault(key, {"app_id": app_id, "app_name": app_name, "builds": {}})

    def _init_build_state(
        self,
        manifests: dict[str, Any] | None = None,
        depots: dict[str, Any] | None = None,
    ) -> BuildState:
        """Return a fresh build state dict with explicit defaults."""
        return init_build_state(manifests=manifests, depots=depots)

    def _log_to_collected(
        self,
        app_id: str,
        build_id: str | None,
        app_name: str,
        game_key: str | None = None,
        manifests: dict[str, Any] | None = None,
        depots: dict[str, Any] | None = None,
        **extra_fields: Any,
    ) -> None:
        """Update the in-memory collection state and persist to disk."""
        if not build_id:
            return

        build_id_str = str(build_id)

        def _apply(d: dict[str, Any]) -> None:
            key = game_key or get_game_key(app_name, app_id)
            entry = d.setdefault(key, {"app_id": str(app_id), "app_name": app_name, "builds": {}})
            state = entry["builds"].setdefault(build_id_str, init_build_state())
            m_dict = state.setdefault("manifests", {"harvested": False, "healthy": None, "archived": None})
            d_dict = state.setdefault("depots", {"downloaded": False, "healthy": None, "archived": None})

            if manifests:
                m_dict.update(manifests)
            if depots:
                d_dict.update(depots)
            for field, value in extra_fields.items():
                state[field] = value

        if self._current_session is not None:
            _apply(self._current_session)
        else:
            lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
            with lock:
                data = utils.read_json(self.collected_file) or {}
                _apply(data)
                utils.write_json(self.collected_file, data)

    def _print_summary(self, results: list[dict[str, Any]]) -> None:
        """Log a formatted summary table for a batch operation."""
        print_summary(results, verbose=self.verbose, log_func=logger.info)
