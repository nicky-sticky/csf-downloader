import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from csf_downloader.core import config, utils
from csf_downloader.core.helpers import get_game_dir, is_protected
from csf_downloader.services.collection.helpers import (
    STATUS_NO,
    init_build_state,
    parse_depot_slug,
    parse_log_health,
    parse_log_name,
    read_log,
    resolve_depot_status,
    resolve_manifest_status,
)

logger = logging.getLogger("csf_downloader.services.collection")


class DiscoveryMixin:
    """Provides disk scanning, metadata auditing, and status table rendering."""

    collected_file: str | Path
    manifest_dir: Path
    depot_dir: Path
    verbose: bool

    def status(self, app_id: str | None = None) -> dict[str, Any] | None:
        """
        Produce a formatted status table and return matching entries.
        Args:
            app_id: Filter by Steam App ID.
        Returns:
            Matched collection entries, or None.
        """
        targets = self._get_targets(app_id=str(app_id) if app_id is not None else None)
        if not targets:
            logger.info("No games found in collection")
            return None

        header = f"{'app_name':<50} {'app_id':<10} {'build_id':<12} {'manifest':<10} {'depots':<10}"
        rows = [
            row
            for _, cfg in sorted(targets.items(), key=lambda x: x[1].get("app_name", "").lower())
            for row in self._build_status_rows(cfg)
        ]
        output = "\n".join(["", header, "-" * 95, *rows, ""])

        if self.verbose:
            logger.info(output)

        return targets

    def scan(self) -> dict[str, Any]:
        """Rebuild collection.json by auditing files on disk, preserving tracked games."""
        logger.info("Starting collection scan (manifests=True, depots=True)")
        lock = utils.get_file_lock(self.collected_file, timeout=config.settings.file_lock_timeout)
        with lock:
            existing = utils.read_json(self.collected_file) or {}
            collection = {}

            # Preserve tracked games from existing collection, resetting builds to sync from disk
            for key, entry in existing.items():
                if isinstance(entry, dict) and "app_id" in entry:
                    collection[key] = {
                        "app_id": entry["app_id"],
                        "app_name": entry.get("app_name") or f"appid_{entry['app_id']}",
                        "builds": {},
                    }

            self._scan_root(self.manifest_dir, collection, kind="manifest")
            self._scan_root(self.depot_dir, collection, kind="depot")

            utils.write_json(self.collected_file, collection)
        logger.info(f"Collection scan complete. Rebuilt {len(collection)} games.")
        return {"status": "Complete", "apps": len(collection)}

    def _build_status_rows(self, cfg: dict[str, Any]) -> list[str]:
        """Generate formatted status rows for an app across all builds."""
        app_name = cfg.get("app_name", "Unknown")
        a_id = str(cfg.get("app_id", "???"))
        builds = cfg.get("builds", {})

        if not builds:
            return [f"{app_name:<50} {a_id:<10} {'None':<12} {STATUS_NO:<10} {STATUS_NO:<10}"]

        return [
            f"{app_name:<50} {a_id:<10} {b_id:<12} {resolve_manifest_status(info):<10} {resolve_depot_status(info):<10}"
            for b_id, info in sorted(builds.items(), key=lambda x: int(x[0]) if x[0].isdigit() else 0, reverse=True)
        ]

    def _scan_root(self, root: str | Path, collection: dict[str, Any], kind: str) -> None:
        """Walk a directory root and register manifests or depots into collection state."""
        root_path = Path(root)
        if not root_path.is_dir():
            return

        for game_dir in root_path.iterdir():
            if not game_dir.is_dir() or game_dir.name.startswith("."):
                continue

            parsed_a_id, parsed_name = parse_depot_slug(game_dir.name)
            disc_name = None

            # First pass: look for discovery.log
            for _b_id, b_dir in self._iter_build_dirs(game_dir):
                d_log = b_dir / "discovery.log"
                if d_log.is_file():
                    text = read_log(d_log)
                    if text:
                        disc_name = parse_log_name(text) or disc_name

            a_id = parsed_a_id
            app_name = disc_name or parsed_name

            if not a_id:
                continue

            entry = self._get_or_create_entry(collection, a_id, app_name)
            if app_name and entry.get("app_name") in (f"appid_{a_id}", "Unknown", None):
                entry["app_name"] = app_name

            for b_id, b_dir in self._iter_build_dirs(game_dir):
                recovered_name = self._audit_build_metadata(entry, b_id, b_dir, kind=kind)
                if recovered_name and entry.get("app_name") in (f"appid_{a_id}", "Unknown", None):
                    entry["app_name"] = recovered_name

    def _iter_build_dirs(self, game_dir: Path) -> Iterator[tuple[str, Path]]:
        """Yield (build_id, directory_path) for numeric directories in game_dir."""
        for b_dir in game_dir.iterdir():
            if b_dir.is_dir() and b_dir.name.isdigit():
                yield b_dir.name, b_dir

    def _audit_build_metadata(
        self,
        entry: dict[str, Any],
        build_id: str,
        b_dir: Path,
        kind: str,
    ) -> str | None:
        """Audit disk contents for a build directory, updating the entry state in-place."""
        state = entry["builds"].setdefault(build_id, init_build_state())
        section = "manifests" if kind == "manifest" else "depots"
        flag = "harvested" if kind == "manifest" else "downloaded"
        health_key = "healthy"
        archived_key = "archived"

        has_files = any(not f.name.startswith(".") for f in b_dir.iterdir())
        is_archived = is_protected(b_dir)

        sec = state.setdefault(section, {})
        sec[archived_key] = is_archived

        app_name = None
        if has_files:
            sec[flag] = True

            log_name = "discovery.log" if kind == "manifest" else "verification.log"
            log_path = b_dir / log_name
            if log_path.is_file():
                log_text = read_log(log_path)
                if log_text:
                    health = parse_log_health(log_text)
                    rec_name = parse_log_name(log_text)
                    if rec_name:
                        app_name = rec_name
                    if health is not None:
                        sec[health_key] = health

        return app_name

    def _check_download_status(
        self,
        app_id: str,
        app_name: str,
        build_id: str | None,
    ) -> bool:
        """Check whether a game build's depot files exist on disk."""
        game_dir = Path(get_game_dir(app_id, app_name, build_id, root_dir=self.depot_dir))
        try:
            return game_dir.is_dir() and any(not f.name.startswith(".") for f in game_dir.iterdir())
        except Exception:
            return False
