import logging
from pathlib import Path
from typing import Any

from csf_downloader.core import config, utils
from csf_downloader.core.helpers import (
    get_game_build_dir,
    get_manifest_build_dir,
    is_protected,
)
from csf_downloader.services.collection.helpers import (
    apply_keep,
    get_depot_state,
    get_manifest_state,
    safe_rmtree,
)

logger = logging.getLogger("csf_downloader.services.collection")


class RetentionMixin:
    """Provides retention management: clean, archive, unarchive, and retention checks."""

    collected_file: str | Path
    manifest_dir: Path
    depot_dir: Path

    def clean(
        self,
        app_id: str | None = None,
        clean_after: int | None = None,
        purge_after: int = 0,
        build_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Archive old manifests, delete old depot dirs, and optionally purge older builds.
        - clean_after: Keep newest N healthy builds active.
          Builds older than this have depots deleted and manifests archived.
        - purge_after: Permanently purge all files and collection tracking older than M healthy builds (0 to disable).
        - Archived dirs and builds at/newer than each boundary are never touched.
        - The current (latest) build can NEVER be cleaned or purged.
        """
        app_id = str(app_id) if app_id is not None else None
        build_id = str(build_id) if build_id is not None else None
        clean_after = max(1, int(clean_after or 1))
        purge_after = max(0, int(purge_after or 0))

        if purge_after > 0 and purge_after <= clean_after:
            logger.warning(
                f"Clean: purge_after ({purge_after}) must be greater than clean_after ({clean_after}); disabling purge"
            )
            purge_after = 0

        def _num(b_id: str) -> int:
            return int(b_id) if b_id.isdigit() else 0

        totals = {
            "manifests_archived": 0,
            "depots_deleted": 0,
            "builds_purged": 0,
            "games": 0,
        }
        targets = self._get_targets(app_id=app_id)
        if not targets:
            logger.info("Clean: no matching games")
            return {"success": True, **totals}

        for game_key, cfg in targets.items():
            app_name = cfg.get("app_name") or "Unknown"
            a_id = str(cfg.get("app_id"))
            builds_map = cfg.get("builds", {})
            if not builds_map:
                continue

            all_b_ids = sorted(builds_map.keys(), key=_num, reverse=True)
            latest_b_id = all_b_ids[0] if all_b_ids else None

            archived = 0
            deleted = 0
            purged = 0
            surviving: dict[str, dict[str, Any]] = {}
            dropped: list[str] = []

            if build_id is not None:
                if str(build_id) in builds_map:
                    target_b_ids = [str(build_id)]
                else:
                    logger.warning(f"Clean: Build {build_id} not found in collection for {app_name} ({a_id})")
                    target_b_ids = []
                clean_boundary = None
                purge_boundary = None
            else:
                target_b_ids = list(builds_map.keys())
                healthy_builds = sorted(
                    (
                        b
                        for b, s in builds_map.items()
                        if get_manifest_state(s).get("healthy") is True and get_depot_state(s).get("healthy") is True
                    ),
                    key=_num,
                    reverse=True,
                )
                if not healthy_builds or len(healthy_builds) < clean_after:
                    logger.info(
                        f"Skipping clean for {app_name} ({a_id}) -> fewer than {clean_after} fully healthy "
                        f"builds (found {len(healthy_builds)})"
                    )
                    continue
                clean_boundary = _num(healthy_builds[clean_after - 1])
                purge_boundary = (
                    _num(healthy_builds[purge_after - 1])
                    if (purge_after > 0 and len(healthy_builds) >= purge_after)
                    else None
                )

            for b_id in target_b_ids:
                b_num = _num(b_id)
                # In retention runs (build_id is None), the current (newest) build can never be cleaned or purged
                if build_id is None and str(b_id) == str(latest_b_id):
                    continue

                state = builds_map[b_id]
                m_dir = get_manifest_build_dir(a_id, app_name, b_id, root_dir=self.manifest_dir)
                d_dir = get_game_build_dir(a_id, app_name, b_id, root_dir=self.depot_dir)
                had_m = m_dir.is_dir()
                had_d = d_dir.is_dir()

                # Tier 3: Purge (older than purge_boundary)
                should_purge = (build_id is None) and (purge_boundary is not None and b_num < purge_boundary)
                if should_purge:
                    if had_m:
                        logger.info(f"Purging manifest directory: {m_dir} for {app_name} ({a_id}), Build ID: {b_id}...")
                        safe_rmtree(m_dir)
                    if had_d:
                        logger.info(f"Purging depot directory: {d_dir} for {app_name} ({a_id}), Build ID: {b_id}...")
                        safe_rmtree(d_dir)
                    dropped.append(str(b_id))
                    purged += 1
                    logger.info(f"Purged build {b_id} for {app_name} ({a_id})")
                    continue

                # Tier 2: Clean (older than clean_boundary, or single build clean)
                should_clean = (build_id is not None) or (clean_boundary is not None and b_num < clean_boundary)
                if not should_clean:
                    continue

                if not had_m and not had_d and build_id is not None:
                    logger.info(
                        f"Skipping {app_name} ({a_id}), Build ID: {b_id} -> "
                        "No manifest or depot directories found on disk"
                    )
                    continue

                should_archive_m = not is_protected(m_dir)
                if should_archive_m:
                    apply_keep(m_dir, True)
                    archived += 1
                    logger.info(f"Archived manifests (.archived) for {app_name} ({a_id}), Build ID: {b_id}")

                should_delete_d = not is_protected(d_dir)
                if should_delete_d:
                    if had_d:
                        logger.info(f"Deleting depot directory: {d_dir} for {app_name} ({a_id}), Build ID: {b_id}...")
                        safe_rmtree(d_dir)
                    d_dir.mkdir(parents=True, exist_ok=True)
                    (d_dir / ".archived").touch()
                    deleted += 1
                    logger.info(f"Archived depots (.archived) for {app_name} ({a_id}), Build ID: {b_id}")
                elif had_d and is_protected(d_dir) and build_id is not None:
                    logger.info(
                        f"Skipping depot deletion for {app_name} ({a_id}), Build ID: {b_id} -> "
                        "Depots are archived (.archived)"
                    )

                m_existing = get_manifest_state(state)
                d_existing = get_depot_state(state)
                has_depots = self._check_download_status(a_id, app_name, b_id)
                updates = {
                    "manifests": {
                        "harvested": m_existing.get("harvested", False),
                        "healthy": m_existing.get("healthy"),
                        "archived": is_protected(m_dir),
                    },
                    "depots": {
                        "downloaded": has_depots,
                        "healthy": d_existing.get("healthy") if has_depots else None,
                        "archived": is_protected(d_dir) if d_dir.is_dir() else None,
                    },
                }
                surviving[b_id] = updates

            totals["manifests_archived"] += archived
            totals["depots_deleted"] += deleted
            totals["builds_purged"] += purged
            totals["games"] += 1
            logger.info(
                f"Clean complete for {app_name} ({a_id}): archived {archived} manifest(s), "
                f"deleted {deleted} depot set(s), purged {purged} build(s)"
            )

            lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
            with lock:
                data = utils.read_json(self.collected_file) or {}
                entry = data.get(game_key)
                if entry:
                    bmap = entry.setdefault("builds", {})
                    for b_id, updates in surviving.items():
                        state = bmap.get(str(b_id))
                        if state is not None:
                            if "manifests" in updates:
                                state.setdefault("manifests", {}).update(updates["manifests"])
                            if "depots" in updates:
                                state.setdefault("depots", {}).update(updates["depots"])
                    for b_id in dropped:
                        bmap.pop(str(b_id), None)
                    utils.write_json(self.collected_file, data)

        return {"success": True, **totals}

    def archive(
        self,
        app_id: str,
        build_id: str | None = None,
        manifests: bool = True,
        depots: bool = True,
    ) -> dict[str, Any]:
        """Write .archived markers to archive manifests and/or depots for a build (or all builds)."""
        return self._set_archive(app_id, build_id, manifests, depots, keep=True)

    def unarchive(
        self,
        app_id: str,
        build_id: str | None = None,
        manifests: bool = True,
        depots: bool = True,
    ) -> dict[str, Any]:
        """Remove .archived markers, returning the build to the active lifecycle."""
        return self._set_archive(app_id, build_id, manifests, depots, keep=False)

    def _set_archive(
        self,
        app_id: str,
        build_id: str | None,
        manifests: bool,
        depots: bool,
        keep: bool,
    ) -> dict[str, Any]:
        """Write or remove .archived markers and mirror the archived flags in collection.json."""
        app_id = str(app_id)
        build_id = str(build_id) if build_id is not None else None
        targets = self._get_targets(app_id=app_id)
        if not targets:
            logger.warning(f"No game with App ID {app_id} in collection - run a scan first")
            return {"success": False, "app_id": app_id, "error": "Game not found in collection"}

        per_build: list[dict[str, Any]] = []

        for game_key, cfg in targets.items():
            app_name = cfg.get("app_name") or f"appid_{app_id}"
            build_ids = list(cfg.get("builds", {}).keys())
            b_ids = [str(build_id)] if build_id else build_ids
            if not b_ids:
                continue

            state_updates: dict[str, dict[str, bool]] = {}
            for b_id in b_ids:
                m_dir = get_manifest_build_dir(app_id, app_name, b_id, root_dir=self.manifest_dir)
                d_dir = get_game_build_dir(app_id, app_name, b_id, root_dir=self.depot_dir)
                result: dict[str, Any] = {"build_id": b_id}
                if manifests:
                    result["manifests"] = apply_keep(m_dir, keep)
                    if result["manifests"] in ("archived", "unarchived"):
                        verb = "Archived" if keep else "Unarchived"
                        logger.info(f"{verb} manifests for {app_name} ({app_id}), Build ID: {b_id}")
                if depots:
                    result["depots"] = apply_keep(d_dir, keep)
                    if result["depots"] in ("archived", "unarchived"):
                        verb = "Archived" if keep else "Unarchived"
                        logger.info(f"{verb} depots for {app_name} ({app_id}), Build ID: {b_id}")
                per_build.append(result)

                m_existing = get_manifest_state(cfg.get("builds", {}).get(b_id, {}))
                d_existing = get_depot_state(cfg.get("builds", {}).get(b_id, {}))
                state_updates[str(b_id)] = {
                    "manifests": {
                        "harvested": m_existing.get("harvested", False),
                        "healthy": m_existing.get("healthy"),
                        "archived": is_protected(m_dir),
                    },
                    "depots": {
                        "downloaded": d_existing.get("downloaded", False),
                        "healthy": d_existing.get("healthy"),
                        "archived": is_protected(d_dir),
                    },
                }

            if state_updates:
                self._persist_build_state(game_key, state_updates)

        return {
            "success": True,
            "app_id": app_id,
            "action": "archive" if keep else "unarchive",
            "builds": per_build,
        }

    @staticmethod
    def is_build_archived(cfg: dict[str, Any], build_id: str) -> bool:
        """
        Check if an older build is effectively archived:
        - Must be an older build (not the latest numeric build ID).
        - Archived if both manifests and depots are marked as archived.
        """
        builds = cfg.get("builds", {})
        if not builds:
            return False
        sorted_bids = sorted(builds.keys(), key=lambda b: int(b) if str(b).isdigit() else 0)
        latest_bid = str(sorted_bids[-1]) if sorted_bids else None
        target_bid = str(build_id)
        if target_bid == latest_bid:
            return False

        state = builds.get(target_bid, {})
        m_s = get_manifest_state(state)
        d_s = get_depot_state(state)
        return m_s.get("archived") is True and d_s.get("archived") is True
