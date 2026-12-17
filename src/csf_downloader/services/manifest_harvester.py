import asyncio
import logging
import re
import shutil
import stat
import tempfile
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

from csf_downloader.core import config
from csf_downloader.core.helpers import (
    get_manifest_build_dir,
    get_steam_product_info,
    parse_csv_list,
    parse_lua_file,
    parse_vdf_keys,
)
from csf_downloader.core.manifest import is_valid_manifest_file
from csf_downloader.core.utils import normalize_entry, read_json, save_text, write_json
from csf_downloader.models import CredsFile
from csf_downloader.services.manifest_auditor import ManifestAuditor
from csf_downloader.services.providers.base import ManifestProvider
from csf_downloader.services.providers.github.github import GithubManifestProvider
from csf_downloader.services.providers.hubcapdb.hubcapdb import HubcapDBManifestProvider
from csf_downloader.services.providers.manifesthub.manifesthub import ManifestHubManifestProvider
from csf_downloader.services.providers.ryuu.ryuu import RyuuManifestProvider

logger = logging.getLogger(__name__)

KEY_REGEX = re.compile(r'"(\d+)"\s+"([a-fA-F0-9]{64})"')
OFFLINE_SOURCES = frozenset(["steam", "offline"])

# Maps file extensions to metadata merge handlers
EXTENSION_HANDLER_MAP = {
    ".lua": "_merge_lua_metadata",
    ".json": "_merge_json_metadata",
    ".manifest": "_merge_manifest_file",
    ".acf": "_merge_key_file",
    ".vdf": "_merge_key_file",
}


class ManifestHarvester:
    """
    Harvests Steam manifest data from multiple providers.
    Generates LUA scripts and performs audit reporting.
    Attributes:
        creds_file: Path to the JSON credentials file.
        credentials: Loaded provider credentials.
        filters: Active filter state.
        providers: Mapping of provider labels to instances.
        auditor: Auditor service instance.
    """

    def __init__(self, manifest_dir: str | Path | None = None, creds_file: str | Path = "creds.json") -> None:
        self.manifest_dir = Path(manifest_dir) if manifest_dir else config.settings.harvested_manifest_dir
        self.creds_file = Path(creds_file)
        self.filters = config.FILTERS.copy()
        self.reload_credentials()
        self.auditor = ManifestAuditor(filters=self.filters)

    def reload_credentials(self) -> None:
        """Reload credentials from creds_file and refresh provider instances."""
        self.credentials: CredsFile = read_json(self.creds_file) or {}
        self.providers = {
            "github": GithubManifestProvider(
                download_path=None,
                github_token=self.credentials.get("github_token"),
            ),
            "manifesthub": ManifestHubManifestProvider(
                download_path=None,
                api_key=self.credentials.get("manifesthub_api_key"),
            ),
            "hubcapdb": HubcapDBManifestProvider(
                download_path=None,
                api_key=self.credentials.get("hubcapdb_api_key"),
            ),
            "ryuu": RyuuManifestProvider(
                download_path=None,
                api_key=self.credentials.get("ryuu_api_key"),
            ),
        }

    async def harvest(
        self,
        app_id: str,
        build_id: str | None = None,
        app_name: str = "",
        source: str = "all",
        filters: dict[str, Any] | None = None,
        force: bool = False,
        **kwargs: object,
    ) -> dict[str, Any]:
        """
        Harvest raw manifests from providers to disk (setup -> harvest/sweep).
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            source: Provider key or "all".
            filters: Optional configuration overrides.
            force: Ignore existing cache.
            **kwargs: Extra parameters.
        Returns:
            Result indicating success, build info, and fetched sources.
        """
        # 1. SETUP: Normalization, Directories, PICS, and Filters
        app_id = str(app_id)
        build_id = str(build_id)
        if filters:
            self._apply_filters(filters)

        manifest_build_dir = get_manifest_build_dir(app_id, app_name, build_id, root_dir=self.manifest_dir)
        if not manifest_build_dir:
            res = self._init_harvest_result(app_id, app_name, build_id, None)
            res["error"] = "Invalid build directory"
            return res

        manifest_build_dir = Path(manifest_build_dir)
        p_info = await self._get_pics_info(app_id, build_id, manifest_build_dir)
        if not p_info:
            logger.error(f"Failed to resolve PICS metadata for App ID {app_id}")
            return self._init_harvest_result(app_id, app_name, build_id, str(manifest_build_dir))

        # 2. ACQUISITION: Online Harvest OR Offline Cache Sweep
        logger.info(f"Initiating {source.upper()} manifest workflow for {app_name} ({app_id})")
        self._apply_local_filters(manifest_build_dir)

        if source and source.lower() in ("none", "offline"):
            sources = self._get_cached_sources(manifest_build_dir)
            logger.info(f"Harvest complete. Sources: {', '.join(sources) or 'None'}")
        else:
            sources = await self._harvest_from_providers(
                app_id, build_id, app_name, source, p_info, manifest_build_dir, force=force
            )
            if not sources and not force:
                logger.error(f"Failed to harvest any manifests for App ID {app_id} from sources: {source}")
                return self._init_harvest_result(app_id, app_name, build_id, str(manifest_build_dir))

        return {
            "success": True,
            "app_id": app_id,
            "app_name": app_name,
            "build_id": build_id,
            "manifest_build_dir": str(manifest_build_dir),
            "sources": list(sources) if sources else [],
        }

    async def filter(
        self,
        app_id: str,
        build_id: str | None = None,
        app_name: str = "",
        filters: dict[str, Any] | None = None,
        **kwargs: object,
    ) -> dict[str, Any]:
        """
        Filters and aligns manifests, generates LUA/ACF files, and audits depot health.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            filters: Optional configuration overrides.
            **kwargs: Extra parameters.
        Returns:
            Consolidated audit and post-processing results.
        """
        # 1. SETUP: Normalization, Directories, PICS, and Filters
        app_id = str(app_id)
        build_id = str(build_id)
        if filters:
            self._apply_filters(filters)

        manifest_build_dir = get_manifest_build_dir(app_id, app_name, build_id, root_dir=self.manifest_dir)
        if not manifest_build_dir:
            res = self._init_harvest_result(app_id, app_name, build_id, None)
            res["error"] = "Invalid build directory"
            return res

        manifest_build_dir = Path(manifest_build_dir)
        p_info = await self._get_pics_info(app_id, build_id, manifest_build_dir)
        if not p_info:
            logger.error(f"Failed to resolve PICS metadata for App ID {app_id}")
            return self._init_harvest_result(app_id, app_name, build_id, str(manifest_build_dir))

        # 3. PROCESSING: Flush stale files, aggregate metadata, and generate LUA
        excludes = self._get_excludes(app_id, build_id, manifest_build_dir)
        self._flush_root_metadata(manifest_build_dir)
        meta = self._aggregate_metadata(manifest_build_dir, p_info)
        self._generate_lua(app_id, build_id, app_name, meta, p_info, manifest_build_dir, excludes=excludes)

        # 4. AUDIT: Run the analytical auditor
        audit_res = self.auditor.audit(
            app_id,
            build_id,
            app_name,
            meta,
            p_info,
            self._check_depot_filters,
            manifest_build_dir,
            excludes=excludes,
        )

        # 5. POST-PROCESS: Save config and sync aligned manifests
        self._save_filters(manifest_build_dir)
        self._sync_aligned_manifests(audit_res["aligned_manifests"], meta, manifest_build_dir)

        # Get cached/offline sources used for report completeness
        sources = self._get_cached_sources(manifest_build_dir)

        # 6. RETURN: Consolidated result
        is_healthy = bool(audit_res.get("healthy", False))
        logger.info(f"Filter complete. Sources: {', '.join(sources) or 'None'}")
        return {
            "success": True,
            "healthy": is_healthy,
            "app_id": app_id,
            "app_name": app_name,
            "build_id": build_id,
            "manifest_build_dir": str(manifest_build_dir),
            "critical_count": audit_res["stats"]["critical"],
            "sources": list(sources) if sources else [],
            "audit": audit_res,
        }

    def _flush_root_metadata(self, manifest_build_dir: str | Path) -> None:
        """Clear stale root-level metadata artifacts to ensure authoritative auditing."""
        manifest_build_path = Path(manifest_build_dir)
        for f in manifest_build_path.iterdir():
            if not f.is_file():
                continue

            # Target root-level manifests, LUA scripts, and VDF keys
            ext = f.suffix.lower()
            if ext in (".manifest", ".lua", ".vdf"):
                try:
                    f.chmod(stat.S_IWRITE)
                    f.unlink()
                except Exception:
                    logger.debug(f"Failed to flush {f.name}")

    def _generate_lua(
        self,
        app_id: str,
        build_id: str | None,
        app_name: str,
        meta: dict[str, Any],
        p_info: dict[str, Any] | None,
        manifest_build_dir: str | Path,
        excludes: dict[str, Any] | None = None,
    ) -> None:
        """Generate a CSF-compatible LUA script for the Steam console."""
        manifest_build_path = Path(manifest_build_dir)
        logger.info(f"Generating LUA for {app_name} ({app_id}), Build ID: {build_id} -> {manifest_build_path}")
        key_map = dict(self._prepare_key_list(meta.get("keys", {})))

        lines = [
            f"-- Generated LUA for App ID {app_id}",
            f"-- Game: {app_name}",
            f"-- Build ID: {build_id}",
            f"-- Total Keys: {len(key_map)}",
            "",
        ]
        lines += self._build_depot_lines(app_id, key_map, p_info or {}, meta.get("depots", {}), excludes=excludes)
        lines += self._build_token_lines(
            meta.get("tokens", {}),
            meta.get("extras", {}),
        )
        # NOTE: the '1' argument in addappid is Steam's internal is_decrypted flag
        lines += [
            "",
            "-- NOTE: addappid(id, 1, hex) uses '1' as the Steam internal 'is_decrypted' flag.",
        ]

        lua_path = manifest_build_path / f"{app_id}.lua"
        save_text(lua_path, lines)

    def _sync_aligned_manifests(
        self, aligned_manifests: dict[str, str], meta: dict[str, Any], manifest_build_dir: str | Path
    ) -> None:
        """Sync fresh aligned manifests from provider folders to root."""
        manifest_build_path = Path(manifest_build_dir)
        for depotid, source in aligned_manifests.items():
            if source in OFFLINE_SOURCES:
                continue

            harvested_mid = meta["depots"].get(depotid, {}).get("harvested_mid")
            if not harvested_mid:
                continue

            filename = f"{depotid}_{harvested_mid}.manifest"
            src = manifest_build_path / source / filename
            dest = manifest_build_path / filename

            if src.exists():
                try:
                    if src.stat().st_size > 0 and not is_valid_manifest_file(src):
                        logger.error(f"Refusing to sync corrupt manifest {filename} from {source}")
                        continue
                    shutil.copy(src, dest)
                    dest.chmod(stat.S_IWRITE)
                    logger.debug(f"Synced manifest {filename} from {source}")
                except Exception as e:
                    logger.error(f"Failed to sync manifest {filename} from {source}: {e}")
            else:
                logger.warning(f"Aligned manifest {filename} missing from: {source}")

    def _apply_filters(self, overrides: dict[str, Any]) -> None:
        """Merge filter overrides into active state and sync the auditor."""
        self.filters.update(overrides)
        self.auditor.filters = self.filters

    def _apply_local_filters(self, manifest_build_dir: str | Path) -> None:
        """Load persistent filter overrides from build dir."""
        path = Path(manifest_build_dir) / "filters.json"
        if path.exists():
            overrides = read_json(path)
            if overrides:
                self._apply_filters(overrides)

    def _save_filters(self, manifest_build_dir: str | Path) -> None:
        """Save active filters to build dir."""
        path = Path(manifest_build_dir) / "filters.json"
        write_json(path, self.filters)

    # --- Provider Orchestration ---

    async def _harvest_from_providers(
        self,
        app_id: str,
        build_id: str | None,
        app_name: str,
        source: str,
        p_info: dict[str, Any] | None,
        manifest_build_dir: str | Path,
        force: bool = False,
    ) -> list[str]:
        """Download manifests from one or all providers concurrently and detect manual files."""
        manifest_build_path = Path(manifest_build_dir)
        manual_files = self._get_manual_files(manifest_build_path) if source in ("all", "manual") else []

        if source == "manual":
            if manual_files:
                logger.info(
                    f"Using {len(manual_files)} manual file(s) for {app_name} ({app_id}) -> "
                    f"{manifest_build_path / 'manual'}"
                )
            sourced = ["manual"] if manual_files else []
            logger.info(f"Harvest complete. Sources: {', '.join(sourced) or 'None'}")
            return sourced

        if source == "all":
            creds = read_json(self.creds_file) or self.credentials
            targets = [p for p in self.providers if creds.get(f"{p}_enabled", True)]
            if not targets and not manual_files:
                logger.warning("No manifest providers are enabled in credentials.")
                return []
        else:
            targets = [source]

        cached = set()
        to_harvest = []
        for target in targets:
            if not force and self._provider_has_cached_files(manifest_build_path, target):
                cached.add(target)
            else:
                to_harvest.append(target)
                shutil.rmtree(manifest_build_path / target, ignore_errors=True)

        tasks = self._build_provider_tasks(app_id, build_id, app_name, to_harvest, p_info, manifest_build_path)
        fresh = set()
        for p_id, success in await asyncio.gather(*tasks):
            if success:
                fresh.add(p_id)
            else:
                shutil.rmtree(manifest_build_path / p_id, ignore_errors=True)

        if manual_files:
            logger.info(
                f"Using {len(manual_files)} manual file(s) for {app_name} ({app_id}) -> "
                f"{manifest_build_path / 'manual'}"
            )
            cached.add("manual")

        sourced = sorted(cached | fresh)
        logger.info(f"Harvest complete. Sources: {', '.join(sourced) or 'None'}")
        return sourced

    def _build_provider_tasks(
        self,
        app_id: str,
        build_id: str | None,
        app_name: str,
        targets: list[str],
        p_info: dict[str, Any] | None,
        manifest_build_dir: str | Path,
    ) -> list[Coroutine[Any, Any, tuple[str, bool]]]:
        """Build the list of async download tasks for each target provider."""
        tasks = []
        depots = (p_info or {}).get("depots", {})
        for target in targets:
            provider = self.providers.get(target)
            if not provider:
                logger.warning(f"Provider '{target}' requested but not configured")
                continue

            if provider.needs_depots and depots:
                for depotid, manifestid in depots.items():
                    if manifestid and str(manifestid).isdigit():
                        tasks.append(
                            self._safe_provider_download(
                                provider,
                                app_id,
                                build_id,
                                app_name,
                                manifest_build_dir,
                                depotid=depotid,
                                manifestid=manifestid,
                            )
                        )
            else:
                tasks.append(
                    self._safe_provider_download(
                        provider,
                        app_id,
                        build_id,
                        app_name,
                        manifest_build_dir,
                    )
                )
        return tasks

    async def _safe_provider_download(
        self,
        provider: ManifestProvider,
        app_id: str,
        build_id: str | None,
        app_name: str,
        manifest_build_dir: str | Path,
        **kwargs: object,
    ) -> tuple[str, bool]:
        """Atomically stage then commit a provider download."""
        p_id = provider.provider_id
        temp_stage = tempfile.mkdtemp(prefix=f"csf_{p_id}_")
        manifest_build_path = Path(manifest_build_dir)
        try:
            success = await provider.harvest_appid(app_id, build_id, app_name, temp_stage, **kwargs)
            if success:
                p_dir = manifest_build_path / p_id
                p_dir.mkdir(parents=True, exist_ok=True)
                for filename in Path(temp_stage).iterdir():
                    shutil.move(
                        str(filename),
                        str(p_dir / filename.name),
                    )
            return p_id, bool(success)
        except Exception as e:
            logger.error(f"Provider {p_id} failed for App ID {app_id}: {e}")
            return p_id, False
        finally:
            shutil.rmtree(temp_stage, ignore_errors=True)

    def _provider_has_cached_files(self, manifest_build_dir: str | Path, provider_id: str) -> bool:
        """Check if provider folder exists and is not empty."""
        p_dir = Path(manifest_build_dir) / provider_id
        return p_dir.is_dir() and any(f for f in p_dir.iterdir() if not f.name.startswith("."))

    def _get_manual_files(self, manifest_build_dir: str | Path) -> list[Path]:
        """Return supported metadata files present in the build's manual directory."""
        manual_dir = Path(manifest_build_dir) / "manual"
        if not manual_dir.is_dir():
            return []
        return [
            f
            for f in sorted(manual_dir.iterdir(), key=lambda p: p.name)
            if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in EXTENSION_HANDLER_MAP
        ]

    def _get_cached_sources(self, manifest_build_dir: str | Path) -> list[str]:
        """Return provider IDs and manual source with existing data."""
        manifest_build_path = Path(manifest_build_dir)
        sources = [p for p in self.providers if self._provider_has_cached_files(manifest_build_path, p)]
        if self._get_manual_files(manifest_build_path):
            sources.append("manual")
        return sorted(sources) or ["Cache"]

    # --- Metadata Aggregation ---

    def _aggregate_metadata(
        self, manifest_build_dir: str | Path, p_info: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Aggregate metadata across root, manual, and provider directories."""
        meta = self._init_metadata()
        manifest_build_path = Path(manifest_build_dir)

        # Priority Order: Providers first, then Root, then Manual (highest priority)
        scan_dirs = [
            *((manifest_build_path / p_id, p_id) for p_id in self.providers),
            (manifest_build_path, "root"),
            (manifest_build_path / "manual", "manual"),
        ]

        for directory, label in scan_dirs:
            if directory.is_dir():
                self._scan_directory(directory, meta, label, p_info)
        return meta

    def _scan_directory(
        self, directory: Path, meta: dict[str, Any], source: str, p_info: dict[str, Any] | None = None
    ) -> None:
        """Dispatch files in a directory to merge handlers."""
        for f in sorted(directory.iterdir(), key=lambda p: p.name):
            if not f.is_file():
                continue

            ext = f.suffix.lower()
            handler_name = EXTENSION_HANDLER_MAP.get(ext)
            if handler_name:
                handler = getattr(self, handler_name)
                handler(f, meta, source, p_info=p_info)

    # --- Ingestion Helpers ---

    def _ingest_key(self, depotid: str, key: Any, source: str, meta: dict[str, Any]) -> None:
        """Standardized ingestion of a depot decryption key."""
        if not key or key == "KEYLESS_ACTIVE":
            return
        entry = meta["keys"].setdefault(str(depotid), {"key": key, "sources": set()})
        entry["key"] = key
        entry["sources"].add(source)

    def _ingest_token(self, app_id: str, token: Any, source: str, meta: dict[str, Any]) -> None:
        """Standardized ingestion of an app token."""
        if not token:
            return
        entry = meta["tokens"].setdefault(str(app_id), {"token": token, "sources": set()})
        entry["token"] = token
        entry["sources"].add(source)

    def _ingest_depot(
        self,
        depotid: str,
        manifestid: str,
        source: str,
        meta: dict[str, Any],
        size: str = "0",
        p_info: dict[str, Any] | None = None,
        has_manifest_file: bool = False,
    ) -> None:
        """Standardized ingestion of a depot manifest entry."""
        if not manifestid:
            return

        depotid = str(depotid)
        entry = meta["depots"].setdefault(
            depotid,
            {
                "harvested_mid": manifestid,
                "size": size,
                "sources": set(),
                "manifest_id_map": {},
                "manifest_file_sources": {},
                "corrupt_manifest_sources": {},
            },
        )

        # Alignment Logic: Prefer PICS-aligned manifest IDs
        steam_mid = (p_info or {}).get("depots", {}).get(depotid)
        should_update = True
        if steam_mid:
            current_mid = entry.get("harvested_mid")
            is_new_aligned = manifestid == steam_mid
            is_current_aligned = current_mid == steam_mid

            if is_current_aligned and not is_new_aligned:
                should_update = False
            elif is_new_aligned:
                should_update = True

        if should_update:
            entry["harvested_mid"] = manifestid
            if size and size != "0":
                entry["size"] = str(size)

        entry["sources"].add(source)
        entry.setdefault("manifest_id_map", {}).setdefault(manifestid, set()).add(source)
        if has_manifest_file:
            entry.setdefault("manifest_file_sources", {}).setdefault(manifestid, set()).add(source)

    def _merge_manifest_file(
        self, path: Path, meta: dict[str, Any], source: str, p_info: dict[str, Any] | None = None
    ) -> None:
        """Register a .manifest file's IDs into metadata after integrity validation."""
        match = re.match(r"(\d+)_(\d+)\.manifest", path.name)
        if not match:
            return

        depotid, manifestid = match.groups()
        try:
            file_size = path.stat().st_size
        except OSError:
            return

        if file_size > 0 and not is_valid_manifest_file(path):
            logger.warning(f"Skipping invalid manifest file ({source}): {path.name}")
            entry = meta["depots"].setdefault(
                str(depotid),
                {
                    "harvested_mid": None,
                    "size": "0",
                    "sources": set(),
                    "manifest_id_map": {},
                    "manifest_file_sources": {},
                    "corrupt_manifest_sources": {},
                },
            )
            entry.setdefault("corrupt_manifest_sources", {}).setdefault(manifestid, set()).add(source)
            return

        self._ingest_depot(depotid, manifestid, source, meta, p_info=p_info, has_manifest_file=True)

    def _merge_lua_metadata(
        self, path: Path, meta: dict[str, Any], source: str, p_info: dict[str, Any] | None = None
    ) -> None:
        """Parse a LUA artifact and merge its keys, tokens, and depots."""
        lua_meta = parse_lua_file(path)

        for depotid, raw in lua_meta.get("keys", {}).items():
            if isinstance(raw, str) and (raw.startswith("{") or "sources" in raw):
                continue
            key = raw.get("key") or str(raw) if isinstance(raw, dict) else str(raw)
            self._ingest_key(depotid, key, source, meta)

        for app_id, raw in lua_meta.get("tokens", {}).items():
            token = raw.get("token") or str(raw) if isinstance(raw, dict) else str(raw)
            self._ingest_token(app_id, token, source, meta)

        for app_id in lua_meta.get("extra_appids") or []:
            meta["extras"].setdefault(str(app_id), {"sources": set()})["sources"].add(source)

        for depotid, d_meta in lua_meta.get("depots", {}).items():
            mid = d_meta.get("manifestid") or d_meta.get("gid")
            if mid:
                self._ingest_depot(
                    depotid,
                    mid,
                    source,
                    meta,
                    size=d_meta.get("size", "0"),
                    p_info=p_info,
                )

    def _merge_json_metadata(
        self, path: Path, meta: dict[str, Any], source: str, p_info: dict[str, Any] | None = None
    ) -> None:
        """Parse a JSON artifact and merge depot keys and app tokens."""
        data = read_json(path)
        if not data:
            return

        # Handle structured format (keys: {}, tokens: {})
        if "keys" in data or "tokens" in data:
            for depotid, key in data.get("keys", {}).items():
                self._ingest_key(depotid, key, source, meta)
            for app_id, token in data.get("tokens", {}).items():
                self._ingest_token(app_id, token, source, meta)
            return

        # Handle flat format (dict of ids -> values)
        is_tokens = "token" in path.name.lower() or "app" in path.name.lower()
        ingest_func = self._ingest_token if is_tokens else self._ingest_key
        for k, v in data.items():
            if str(k).isdigit():
                ingest_func(k, v, source, meta)

    def _merge_key_file(
        self, path: Path, meta: dict[str, Any], source: str, p_info: dict[str, Any] | None = None
    ) -> None:
        """Parse an ACF/VDF file for depot decryption keys."""
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
            keys = parse_vdf_keys(content) or dict(KEY_REGEX.findall(content))
            for depotid, key in keys.items():
                self._ingest_key(depotid, key, source, meta)
        except Exception:
            logger.error(f"Failed to merge key file {path}")

    # --- LUA Generation ---

    def _build_depot_lines(
        self,
        app_id: str,
        key_map: dict[str, Any],
        p_info: dict[str, Any],
        depot_meta: dict[str, Any],
        excludes: dict[str, Any] | None = None,
    ) -> list[str]:
        """Build LUA lines for all depots."""
        lines = ["-- MAIN APPLICATION & DEPOTS"]
        depotid_set = set(key_map) | set(p_info.get("depots", {})) | set(depot_meta) | {app_id}
        depotid_list = sorted(
            {k for k in depotid_set if k.isdigit()},
            key=int,
        )

        for depotid in depotid_list:
            lines += self._build_single_depot_entry(app_id, depotid, key_map, p_info, depot_meta, excludes=excludes)

        return lines

    def _build_single_depot_entry(
        self,
        app_id: str,
        depotid: str,
        key_map: dict[str, Any],
        p_info: dict[str, Any],
        depot_meta: dict[str, Any],
        excludes: dict[str, Any] | None = None,
    ) -> list[str]:
        """Build LUA lines for a single depot entry."""
        cfg = p_info.get("depot_configs", {}).get(depotid, {})

        is_base = depotid == str(app_id)
        is_req = bool(p_info.get("depots", {}).get(depotid)) or is_base or bool(cfg)
        is_dlc_app = str(cfg.get("dlcappid")) == depotid

        steam_mid = p_info.get("depots", {}).get(depotid)
        depot_info = depot_meta.get(depotid, {})
        harvested_mid = depot_info.get("harvested_mid")
        harvested_key = key_map.get(depotid)

        commented, reason = self._check_depot_filters(
            depotid,
            steam_mid,
            harvested_mid,
            harvested_key,
            cfg,
            is_base=is_base,
            is_req=is_req,
            is_dlc_app=is_dlc_app,
            excludes=excludes,
        )

        # Skip entirely for OS, language, or architecture mismatches
        if commented and any(reason.startswith(f"{x}:") for x in ("OS", "Lang", "Arch")):
            return []

        pfx = "-- " if commented else ""
        if commented:
            sfx = f" -- {reason}"
        elif is_base and not harvested_key:
            sfx = " -- License Hook (No Key)"
        elif not is_req and harvested_key:
            sfx = " -- Extra Depot Not In Build"
        else:
            sfx = ""

        name = p_info.get("depot_names", {}).get(depotid, "Unknown Depot")
        clean_key = re.sub(r"[^a-fA-F0-9]", "", str(harvested_key or ""))
        key_arg = f', 1, "{clean_key[:128]}"' if clean_key and harvested_key != "KEYLESS_ACTIVE" else ""

        lines = [
            f"-- Depot: {name} ({depotid})",
            f"{pfx}addappid({depotid}{key_arg}){sfx}",
        ]
        final_mid = harvested_mid or steam_mid
        if final_mid:
            size = depot_meta.get(depotid, {}).get("size", "0")
            lines.append(f'{pfx}setManifestid({depotid}, "{final_mid}", {size}){sfx}')

        lines.append("")
        return lines

    def _build_token_lines(self, tokens: dict[str, Any], extras: dict[str, Any]) -> list[str]:
        """Build LUA lines for DLC tokens and associated extra app IDs."""
        if not tokens and not extras:
            return []

        lines = ["-- DLC TOKENS & EXTRA APPIDS"]
        for app_id in sorted(set(tokens) | set(extras), key=int):
            lines.append(f"addappid({app_id})")
            entry = tokens.get(str(app_id))
            if entry:
                token = normalize_entry(entry, "token")
                lines.append(f'addtoken({app_id}, "{token}")')

        return lines

    def _prepare_key_list(self, keys_meta: dict[str, Any]) -> list[tuple[str, Any]]:
        """Transform key metadata into sorted (depotid, key) pairs."""
        pairs = [
            (
                str(depotid),
                info.get("key") if isinstance(info, dict) else str(info),
            )
            for depotid, info in keys_meta.items()
        ]
        return sorted(pairs, key=lambda x: int(x[0]) if x[0].isdigit() else 0)

    # --- Filter Logic ---

    def _check_depot_filters(
        self,
        depotid: str,
        steam_mid: Any,
        harvested_mid: Any,
        harvested_key: Any,
        cfg: dict[str, Any],
        is_base: bool = False,
        is_req: bool = True,
        is_dlc_app: bool = False,
        excludes: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        """Evaluate all active filters for a depot and return a comment/reason pair."""
        # 1. Authoritative Manual Exclusion Check
        reason = (excludes or {}).get(depotid)
        if reason:
            return True, reason

        reasons = []

        # 2. Filter-Based Exclusion (OS, Language, Architecture)
        filter_mappings = [
            ("os", "oslist", "OS"),
            ("lang", "language", "Lang"),
            ("arch", "osarch", "Arch"),
        ]
        for filt_key, cfg_key, label in filter_mappings:
            filt_val = self.filters.get(filt_key)
            cfg_val = cfg.get(cfg_key)
            if filt_val and cfg_val:
                cfg_list = parse_csv_list(cfg_val)
                if not any(t in cfg_list for t in filt_val):
                    return True, f"{label}: {', '.join(cfg_list)}"
                reasons.append(f"{label}: {', '.join(cfg_list)}")

        # 3. License, DLC, Extra, No-ID & No-Key Filters
        # - Include license?
        if is_base:
            if not self.filters.get("include_license"):
                return True, "Include License: false"
            reasons.append("License")

        # - Include DLC?
        if is_dlc_app or cfg.get("dlcappid"):
            if not self.filters.get("include_dlc"):
                return True, "Include DLC: false"
            reasons.append("Include DLC: true")

        # - Include extras?
        if not is_req:
            if not self.filters.get("include_extras", self.filters.get("include_extra", False)):
                return True, "Include Extras: false"
            reasons.append("Include Extras: true")

        # - Include manifests with no IDs?
        if not (steam_mid or harvested_mid) and is_req:
            if not self.filters.get("include_no_ids"):
                return True, "Include No IDs: false"
            reasons.append("Include No IDs: true")

        # - Include manifests with no keys?
        if not harvested_key:
            if not self.filters.get("include_no_keys"):
                return True, "Include No Keys: false"
            reasons.append("Include No Keys: true")

        return False, " | ".join(reasons)

    # --- Internal Helpers ---

    def _init_metadata(self) -> dict[str, Any]:
        """Return a fresh metadata accumulator dict."""
        return {"keys": {}, "tokens": {}, "extras": {}, "depots": {}}

    def _init_harvest_result(
        self,
        app_id: str,
        app_name: str | None = None,
        build_id: str | None = None,
        manifest_build_dir: str | None = None,
    ) -> dict[str, Any]:
        """Return a standardized failure result dict with full architectural parity."""
        return {
            "success": False,
            "healthy": False,
            "app_id": app_id,
            "app_name": app_name,
            "build_id": build_id,
            "manifest_build_dir": manifest_build_dir,
            "critical_count": 0,
            "sources": [],
            "audit": None,
        }

    def _get_excludes(self, app_id: str, build_id: str | None, manifest_build_dir: str | Path) -> dict[str, str]:
        """Aggregate all manual exclusions relevant to this specific build."""
        relevant = {}
        manifest_build_path = Path(manifest_build_dir)

        # 1. Global & App-Wide (Root excludes.json)
        root_excludes = read_json("excludes.json") or {}

        # - Global Set
        g_map = root_excludes.get("global", {})
        if isinstance(g_map, dict):
            relevant.update({str(k): v for k, v in g_map.items()})

        # - App-Wide (common)
        app_map = root_excludes.get(app_id, {})
        if isinstance(app_map, dict):
            c_map = app_map.get("common", {})
            if isinstance(c_map, dict):
                relevant.update({str(k): v for k, v in c_map.items()})

        # 2. Local Overrides (Build folder excludes.json)
        local_path = manifest_build_path / "excludes.json"
        if local_path.exists():
            local_excludes = read_json(local_path)
            if isinstance(local_excludes, dict):
                relevant.update({str(k): v for k, v in local_excludes.items()})

        return relevant

    async def _get_pics_info(
        self, app_id: str, build_id: str | None, manifest_build_dir: str | Path
    ) -> dict[str, Any] | None:
        """Retrieve PICS info from disk cache or Steam."""
        manifest_build_path = Path(manifest_build_dir)
        path = manifest_build_path / "pics.json"
        p_info = read_json(path)

        if not p_info:
            p_info = get_steam_product_info(app_id, build_id=build_id)

        if p_info:
            manifest_build_path.mkdir(parents=True, exist_ok=True)
            write_json(path, p_info)

        return p_info
