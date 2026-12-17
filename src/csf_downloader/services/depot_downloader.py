import logging
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from csf_downloader.core import config
from csf_downloader.core.executable import build_launch_command
from csf_downloader.core.helpers import (
    get_game_dir,
    get_manifest_build_dir,
    parse_acf_file,
    parse_lua_file,
)
from csf_downloader.core.manifest import build_master_registry, verify_file_against_entry

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = object()
_PROGRESS_LINE_RE = re.compile(r"^\s*(\d{1,3})\.\d{2}%\s+")
_DEFAULT_PROGRESS_LOG_INTERVAL = 2.0


class DepotDownloader:
    """
    Data-driven depot downloader.
    Focuses on manifest parsing and executing the underlying CLI download tool.
    Attributes:
        script_dir: Root path of the script.
        libs_dir: Path to external binaries.
        dd_exe: Path to the DepotDownloader executable.
        dd_dll: Path to the DepotDownloader DLL.
        temp_dir: Working directory for temporary files.
    """

    def __init__(self, manifest_dir: str | Path | None = None, depot_dir: str | Path | None = None) -> None:
        self.manifest_dir = Path(manifest_dir) if manifest_dir else config.settings.harvested_manifest_dir
        self.depot_dir = Path(depot_dir) if depot_dir else config.settings.depot_download_dir
        self.libs_dir = config.settings.dd_libs_dir
        self.dd_exe = config.settings.dd_exe
        self.dd_dll = config.settings.dd_dll

        self.temp_dir = Path(tempfile.gettempdir()) / "csf_downloader"
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    def download(
        self,
        app_id: str,
        build_id: str,
        app_name: str,
        force: bool = False,
        validate: bool = False,
        **kwargs: object,
    ) -> bool:
        """
        Parse manifests and download all discovered depot targets with explicit parameters.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            force: Force re-download even if already present.
            validate: Validate existing files and repair missing/corrupt chunks.
            **kwargs: Extra parameters.
        Returns:
            True if all downloads succeed.
        """
        if not self.dd_exe.exists() and not self.dd_dll.exists():
            logger.error(f"DepotDownloader binaries not found in {self.libs_dir}")
            return False

        manifest_build_dir = get_manifest_build_dir(app_id, app_name, build_id, root_dir=self.manifest_dir)
        if not manifest_build_dir:
            logger.error("Manifest directory not found")
            return False

        if not manifest_build_dir.exists():
            logger.error(f"Manifest directory not found: {manifest_build_dir}")
            return False

        key_file = self.temp_dir / f"{app_id}_depotkeys.txt"
        try:
            apps = self._build_app_targets(app_id, app_name, manifest_build_dir)
            if not apps:
                return False

            success = True
            logger.info(f"Starting asset provisioning for {app_name} ({app_id}), Build ID: {build_id}")

            game_dir = get_game_dir(app_id, app_name, build_id, root_dir=self.depot_dir)
            collision_targets = self._build_collision_targets(apps, manifest_build_dir) if len(apps) > 1 else {}

            for app in apps:
                self._prepare_colliding_files(app["depotid"], game_dir, collision_targets.get(app["depotid"], []))
                cmd = self._build_command(app, game_dir, force=force, validate=validate)
                if not self._execute_command(cmd, app.get("app_name", app_id)):
                    success = False

            if success:
                logger.info(f"Successfully downloaded all depots for {app_name} ({app_id}), Build ID: {build_id}")
            else:
                logger.error(f"Failed to download some depots for {app_name} ({app_id}), Build ID: {build_id}")

            return success
        finally:
            if key_file.exists():
                try:
                    key_file.unlink()
                except Exception as e:
                    logger.debug(f"Failed to remove temporary depot keys file: {e}")

    # --- Manifest Parsing ---

    def _build_app_targets(self, app_id: str, app_name: str, manifest_build_dir: str | Path) -> list[dict[str, Any]]:
        """Build a list of download targets from manifest artifacts."""
        manifest_type, manifest_path = self._detect_manifest_type(manifest_build_dir)
        if not manifest_type or not manifest_path:
            return []

        parsers = {
            "lua": parse_lua_file,
            "depotcache": parse_acf_file,
        }

        if manifest_type not in parsers or not manifest_path.exists():
            return []

        data = parsers[manifest_type](manifest_path)
        a_id = str(app_id or data.get("appid") or "")
        if not a_id:
            return []

        return self._parse_depots(data, manifest_build_dir, a_id, app_name, manifest_type)

    def _detect_manifest_type(self, manifest_build_dir: str | Path) -> tuple[str | None, Path | None]:
        """Auto-detect manifest format (LUA vs ACF)."""
        manifest_build_path = Path(manifest_build_dir)
        if not manifest_build_path.exists():
            return None, None

        lua_files = sorted(f for f in manifest_build_path.iterdir() if f.suffix.lower() == ".lua")
        if lua_files:
            return "lua", lua_files[0]

        acf_files = sorted(f for f in manifest_build_path.iterdir() if f.suffix.lower() == ".acf")
        if acf_files:
            return "depotcache", acf_files[0]

        return None, None

    def _parse_depots(
        self, data: dict[str, Any], manifest_build_dir: str | Path, app_id: str, app_name: str, manifest_type: str
    ) -> list[dict[str, Any]]:
        """Analyze individual depots and resolve download configurations."""
        apps = []
        keys = {}

        for depotid, val in data.get("depots", {}).items():
            m_id = val.get("manifestid") or val.get("gid") if isinstance(val, dict) else val
            if not m_id or str(m_id) == "0":
                continue

            path = Path(manifest_build_dir) / f"{depotid}_{m_id}.manifest"
            if not path.exists():
                continue

            cfg = {
                "app_id": app_id,
                "app_name": app_name or data.get("appname") or data.get("name") or app_id,
                "depotid": str(depotid),
                "manifestid": str(m_id),
                "manifest_file": str(path),
            }

            key = self._read_depot_key_file(str(depotid), manifest_build_dir, data, manifest_type)
            if key:
                keys[str(depotid)] = key

            apps.append(cfg)

        if keys:
            path = self._write_depot_keys_file(app_id, keys)
            for app in apps:
                if app["depotid"] in keys:
                    app["depot_keys"] = str(path)

        apps.sort(key=lambda a: (int(a["depotid"]) if str(a["depotid"]).isdigit() else 0, str(a["depotid"])))
        return apps

    def _build_collision_targets(
        self, apps: list[dict[str, Any]], manifest_build_dir: Path
    ) -> dict[str, list[tuple[str, dict[str, Any], list[dict[str, Any]]]]]:
        """Group colliding files by their winning depot ID across the target manifests."""
        manifest_names = [Path(app["manifest_file"]).name for app in apps if app.get("manifest_file")]
        if not manifest_names:
            return {}

        registry_res = build_master_registry(manifest_build_dir, manifest_names)
        if registry_res.invalid_manifests:
            logger.error(f"Corrupt or unparseable manifest(s): {', '.join(registry_res.invalid_manifests)}")

        by_winner: dict[str, list[tuple[str, dict[str, Any], list[dict[str, Any]]]]] = {}
        for rel_path, candidates in registry_res.collisions.items():
            winner = registry_res.registry.get(rel_path)
            if not winner:
                continue
            winner_depot = str(winner["depot_id"])
            competing = [c["entry"] for c in candidates if str(c["depot_id"]) != winner_depot]
            by_winner.setdefault(winner_depot, []).append((rel_path, winner["entry"], competing))

        return by_winner

    def _prepare_colliding_files(
        self,
        depotid: str,
        game_dir: Path,
        targets: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
    ) -> None:
        """Remove shadowed lower-depot colliding files so DepotDownloaderMod writes the winning file."""
        if not targets or not game_dir.exists():
            return

        for rel_path, winner_entry, competing_entries in targets:
            target_path = game_dir / rel_path
            if not target_path.exists() or not target_path.is_file():
                continue

            expected_size = winner_entry.get("size")
            try:
                actual_size = target_path.stat().st_size
            except OSError:
                continue

            mismatch = expected_size is not None and actual_size != expected_size
            if not mismatch and any(c.get("size") == expected_size for c in competing_entries):
                mismatch = not verify_file_against_entry(target_path, winner_entry, log_progress=False)

            if mismatch:
                logger.info(f"Removing shadowed colliding file before depot {depotid} download: {rel_path}")
                try:
                    target_path.chmod(stat.S_IWRITE)
                    target_path.unlink()
                except OSError as e:
                    logger.warning(f"Failed to remove shadowed colliding file {rel_path}: {e}")

    def _read_depot_key_file(
        self, depotid: str, manifest_build_dir: str | Path, data: dict[str, Any], manifest_type: str
    ) -> str | None:
        """Extract depot decryption key from available sources."""
        if manifest_type == "lua":
            return data.get("keys", {}).get(depotid)

        path = Path(manifest_build_dir) / f"{depotid}.depotkey"
        try:
            if path.exists():
                return path.read_bytes().hex()
        except Exception:
            pass

        return None

    def _write_depot_keys_file(self, app_id: str, depot_keys: dict[str, str]) -> Path:
        """Generate common depot-key file for DepotDownloaderMod."""
        path = self.temp_dir / f"{app_id}_depotkeys.txt"
        with open(path, "w", encoding="utf-8") as f:
            for depotid, key in depot_keys.items():
                f.write(f"{depotid};{key}\n")

        return path

    # --- Command Building and Execution ---

    def _build_command(
        self,
        app: dict[str, Any],
        game_dir: str | Path,
        force: bool = False,
        validate: bool = False,
    ) -> list[str]:
        """Construct the subprocess CLI command for DepotDownloaderMod."""
        cmd = build_launch_command(self.dd_exe, self.dd_dll)

        flag_map = {
            "app_id": "-app",
            "depotid": "-depot",
            "manifestid": "-manifest",
            "manifest_file": "-manifestfile",
            "depot_keys": "-depotkeys",
            "branch": "-branch",
        }
        for k, flag in flag_map.items():
            val = app.get(k)
            if val:
                cmd.extend([flag, str(val)])

        if force or validate:
            cmd.append("-validate")

        target_os = app.get("os")
        if not target_os:
            os_filters = config.FILTERS.get("os", [])
            target_os = os_filters[0] if os_filters else "windows"

        if target_os:
            cmd.extend(["-os", str(target_os)])

        target_arch = app.get("arch")
        if not target_arch:
            arch_filters = config.FILTERS.get("arch", [])
            target_arch = arch_filters[0] if isinstance(arch_filters, list) and arch_filters else arch_filters

        cmd.extend(["-dir", str(game_dir)])
        cmd.extend(["-max-downloads", str(config.settings.max_downloads)])
        self._append_auth_flags(cmd)

        return cmd

    def _append_auth_flags(self, cmd: list[str]) -> None:
        """Append authentication parameters from global config/environment."""
        if config.settings.steam_username:
            cmd.extend(["-username", config.settings.steam_username])
            if config.settings.steam_password:
                cmd.extend(["-password", config.settings.steam_password])
            if config.settings.steam_remember_password:
                cmd.append("-remember-password")

    def _execute_command(self, cmd: list[str], name: str, timeout: float | object | None = _DEFAULT_TIMEOUT) -> bool:
        """Launch the downloader process and stream output to telemetry."""
        if timeout is _DEFAULT_TIMEOUT:
            raw_timeout = os.getenv("DEPOT_DOWNLOAD_TIMEOUT", "14400.0")
            try:
                timeout = float(raw_timeout) if raw_timeout.lower() not in ("0", "none", "false") else None
            except ValueError:
                timeout = 14400.0

        safe_cmd = []
        skip = False
        for part in cmd:
            if skip:
                safe_cmd.append("****")
                skip = False
            elif part == "-password":
                safe_cmd.append(part)
                skip = True
            else:
                safe_cmd.append(part)

        logger.info(f"Executing: {' '.join(safe_cmd)}")

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

            raw_interval = os.getenv("DEPOT_PROGRESS_LOG_INTERVAL", str(_DEFAULT_PROGRESS_LOG_INTERVAL))
            try:
                progress_interval = max(0.0, float(raw_interval))
            except ValueError:
                progress_interval = _DEFAULT_PROGRESS_LOG_INTERVAL

            start_time = time.monotonic()
            last_progress_ts = 0.0
            last_progress_pct: int | None = None
            if process.stdout:
                for line in iter(process.stdout.readline, ""):
                    msg = line.strip()
                    now = time.monotonic()
                    if msg:
                        progress_match = _PROGRESS_LINE_RE.match(msg)
                        if progress_match and progress_interval > 0.0:
                            pct = int(progress_match.group(1))
                            should_emit = (
                                pct >= 100 or pct != last_progress_pct or (now - last_progress_ts) >= progress_interval
                            )
                            if should_emit:
                                logger.info(msg)
                                last_progress_ts = now
                                last_progress_pct = pct
                        else:
                            logger.info(msg)
                    if timeout and (now - start_time) > timeout:
                        process.kill()
                        process.wait()
                        logger.error(f"Execution timed out for {name} after {timeout}s")
                        return False

            process.wait()

            if process.returncode == 0:
                logger.info(f"Success: {name}")
                return True

            logger.error(f"Failed: {name} (Code: {process.returncode})")
            return False

        except Exception as e:
            logger.error(f"Execution error for {name}: {e}")
            return False
