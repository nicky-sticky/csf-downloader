import logging
import time
from pathlib import Path
from typing import Any

from csf_downloader.core.manifest import (
    build_master_registry,
    decrypt_manifest_filename,
    hash_file_sha1,
    parse_manifest,
    read_proto,
    read_varint,
    verify_file_against_entry,
)
from csf_downloader.core.utils import sanitize_filename, save_text

logger = logging.getLogger(__name__)


class DepotVerifier:
    """
    Performs high-fidelity SHA1 integrity verification.
    Uses native binary manifest parsing to validate downloaded depot files.
    Refactored to be minimal, robust, and clean while maintaining project styling standards.
    """

    def verify(
        self,
        app_id: str,
        build_id: str,
        app_name: str,
        manifest_build_dir: str | Path,
        game_build_dir: str | Path,
        clean: bool = False,
        prune: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """
        Perform a multi-depot integrity audit with explicit parameters.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            manifest_build_dir: Path to the harvested manifests for this build.
            game_build_dir: Path to the target game build download directory.
            clean: If True, delete corrupted, size-mismatched, or unlisted files.
            prune: If True, delete only unlisted (orphan) files.
            force: If True, ignore existing verification.log and re-verify everything.
        Returns:
            Verification summary dictionary.
        """
        res = self._init_results(app_id, build_id, app_name)

        manifest_build_path = Path(manifest_build_dir)
        game_build_path = Path(game_build_dir)

        if not manifest_build_dir or not manifest_build_path.exists():
            res["errors"].append(f"Manifest build directory not found: {manifest_build_path}")
            return res

        manifests = [f.name for f in manifest_build_path.iterdir() if f.is_file() and f.suffix.lower() == ".manifest"]
        if not manifests:
            res["errors"].append("No .manifest files found")
            return res

        logger.info(f"Starting verification for {app_name} ({app_id}), Build ID: {build_id}")

        # Build master registry from manifest files
        registry_res = build_master_registry(manifest_build_path, manifests)
        registry = registry_res.registry
        parsed_models = registry_res.parsed_models
        for bad_manifest in registry_res.invalid_manifests:
            res["errors"].append(f"Corrupt or unparseable manifest: {bad_manifest}")

        if not parsed_models:
            res["errors"].append("Failed to parse valid file manifests")
            self._generate_report(app_id, build_id, app_name, res, game_build_path)
            return res

        res["manifest_data"] = parsed_models
        logger.info(f"Beginning audit — {len(registry)} unique files across {len(parsed_models)} manifest(s)")

        game_dir = game_build_path / sanitize_filename(app_name)

        # Audit file registry
        self._audit_registry(registry, res, game_dir)
        if clean:
            self._remove_invalid_files(game_dir, res)

        # Audit orphan files
        self._audit_orphans(registry, res, game_dir)
        if prune:
            self._remove_orphan_files(game_dir, res)

        failures = len(res["failed_files"])
        res["is_healthy"] = failures == 0 and not res["errors"] and res["stats"]["total"] > 0

        status = "PASSED" if res["is_healthy"] else "FAILED"
        logger.info(f"Verification complete: {status} ({res['stats']['passed']}/{res['stats']['total']} passed)")

        self._generate_report(app_id, build_id, app_name, res, game_build_path)
        return res

    # --- Internal Logic ---

    def _init_results(self, app_id: str, build_id: str | None, app_name: str) -> dict[str, Any]:
        """Initialize a fresh audit results structure."""
        return {
            "metadata": {
                "app_id": app_id,
                "app_name": app_name or "Unknown",
                "build_id": build_id or "",
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            },
            "is_healthy": False,
            "failed_files": [],
            "orphaned_files": [],
            "stats": {
                "total": 0,
                "checked": 0,
                "passed": 0,
                "failed": 0,
                "missing": 0,
                "orphaned": 0,
            },
            "files": [],
            "orphans": [],
            "errors": [],
            "manifest_data": [],
        }

    def _export_manifest_txt(self, filename: str, model: dict[str, Any], out_dir: str | Path) -> None:
        """Save a readable version of a manifest mirroring the filename with .txt extension."""
        txt_path = Path(out_dir) / f"{filename}.txt"
        lines = []
        for entry in model.get("files", []):
            size = entry.get("size", 0)
            sha = entry.get("sha", "0" * 40)
            name = entry.get("name", "Unknown File")

            s_size = str(size)
            s_sha = str(sha)
            s_name = str(name)
            lines.append(f"{s_size:<12} {s_sha} {s_name}")

        save_text(txt_path, lines)
        logger.info(f"Exported text manifest: {txt_path.name}")

    def _build_master_registry(
        self, manifest_build_dir: str | Path, manifests: list[str]
    ) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
        """Parse all manifests and build a Master Registry (Highest Depot ID Wins)."""
        registry_res = build_master_registry(manifest_build_dir, manifests)
        return registry_res.registry, registry_res.parsed_models

    def _audit_registry(self, registry: dict[str, Any], res: dict[str, Any], game_dir: str | Path) -> None:
        """Audit physical files against a deduplicated master registry."""
        sorted_keys = sorted(registry.keys())
        total = len(sorted_keys)
        game_path = Path(game_dir)

        for idx, name in enumerate(sorted_keys, 1):
            data = registry[name]
            entry = data["entry"]
            m_name = data["manifest"]

            res["stats"]["total"] += 1
            path = game_path / name
            prefix = f"  [{idx}/{total}]"

            if not path.exists():
                res["files"].append({"name": name, "status": "MISSING", "manifest": m_name})
                res["failed_files"].append(name)
                res["stats"]["missing"] += 1
                continue

            if entry.get("flags", 0) & 0x40 or path.is_dir():
                res["stats"]["checked"] += 1
                res["stats"]["passed"] += 1
                res["files"].append({"name": name, "status": "PASS", "manifest": m_name})
                continue

            corrupt = not verify_file_against_entry(path, entry, prefix=prefix, log_progress=True)

            res["stats"]["checked"] += 1
            if corrupt:
                res["files"].append({"name": name, "status": "FAIL", "manifest": m_name})
                res["failed_files"].append(name)
                res["stats"]["failed"] += 1
                logger.error(f"{prefix} FAIL      {name}")
            else:
                res["stats"]["passed"] += 1
                res["files"].append({"name": name, "status": "PASS", "manifest": m_name})
                logger.info(f"{prefix} OK        {name}")

    def _decrypt_manifest_filename(self, base64_str: str, key: bytes) -> str:
        """Decrypt a base64 encoded manifest filename using Steam's ECB+CBC scheme."""
        return decrypt_manifest_filename(base64_str, key)

    def _hash_file(self, path: str | Path) -> str | None:
        """Efficiently calculate SHA1 hash for a file. Returns None on fail."""
        return hash_file_sha1(path)

    def _audit_orphans(self, registry: dict[str, Any], res: dict[str, Any], game_dir: str | Path) -> None:
        """Identify files in game_dir that are not listed in any parsed manifest."""
        game_path = Path(game_dir)
        if not game_path.exists():
            return

        logger.info("Sweeping for orphaned files...")
        orphans = []
        for p in game_path.rglob("*"):
            if p.is_file():
                rel_path = str(p.relative_to(game_path))
                if rel_path not in registry:
                    orphans.append(rel_path)
                    logger.warning(f"  [ORPHAN]   {rel_path}")

        res["orphans"] = orphans
        res["orphaned_files"] = orphans
        res["stats"]["orphaned"] = len(orphans)

    def _remove_invalid_files(self, game_dir: str | Path, res: dict[str, Any]) -> None:
        """Delete files that failed verification (corrupted assets)."""
        if not res["failed_files"]:
            return

        game_path = Path(game_dir)
        logger.info(f"Cleaning {len(res['failed_files'])} invalid file(s)...")
        for name in res["failed_files"]:
            path = game_path / name
            if path.exists():
                try:
                    path.unlink()
                    logger.warning(f"  [CLEANED]  {name}")
                except Exception as e:
                    logger.error(f"  [ERROR]    Failed to clean {name}: {e}")

    def _remove_orphan_files(self, game_dir: str | Path, res: dict[str, Any]) -> None:
        """Delete files not listed in any manifest."""
        if not res["orphans"]:
            return

        game_path = Path(game_dir)
        logger.info(f"Pruning {len(res['orphans'])} orphaned file(s)...")
        for name in res["orphans"]:
            path = game_path / name
            if path.exists():
                try:
                    path.unlink()
                    logger.info(f"  [PRUNED]   {name}")
                except Exception as e:
                    logger.error(f"  [ERROR]    Failed to prune {name}: {e}")

    # --- Manifest Parser ---

    def _parse_manifest(self, path: str | Path | bytes) -> dict[str, Any] | None:
        """Parse binary Steam manifest file."""
        return parse_manifest(path)

    def _read_proto(self, data: bytes, off: int) -> tuple[int, int | bytes | None, int]:
        """Standard Protobuf wire decoder helper."""
        return read_proto(data, off)

    def _read_varint(self, data: bytes, off: int) -> tuple[int, int]:
        """Protobuf Varint decoder helper."""
        return read_varint(data, off)

    # --- Report Generation ---

    def _generate_report(
        self,
        app_id: str,
        build_id: str | None,
        app_name: str,
        res: dict[str, Any],
        game_build_dir: str | Path,
    ) -> None:
        """Generate verification.log and .txt manifest listings in the target directory."""
        # Export simplified (text) manifests
        for m_name, m_model in res.get("manifest_data", []):
            self._export_manifest_txt(m_name, m_model, game_build_dir)

        # Build verification.log sectors
        # [1] STATS
        s_stats = [
            f"  Total Files:           {res['stats']['total']}",
            f"  Files Checked:         {res['stats']['checked']}",
            f"  Files Passed:          {res['stats']['passed']}",
            f"  Files Failed:          {res['stats']['failed']}",
            f"  Files Missing:         {res['stats']['missing']}",
            f"  Orphaned Files:        {res['stats']['orphaned']}",
        ]

        # [2] DETAILED LOG
        s_log = []
        cur_m = None
        for f in res.get("files", []):
            if f["manifest"] != cur_m:
                cur_m = f["manifest"]
                s_log.append(f"\n--- Manifest: {cur_m} ---")

            tag = f"[{f['status']}]".ljust(11)
            s_log.append(f"  {tag} {f['name']}")

        if not s_log:
            s_log = ["  - No Files Evaluated"]

        # [3] FAILURE DETAILS
        s_fail = [f"  - {f}" for f in res.get("failed_files", [])]
        if not s_fail:
            s_fail = ["  - None"]

        # [4] ORPHANED FILES
        s_orphan = [f"  - {f}" for f in res.get("orphans", [])]
        if not s_orphan:
            s_orphan = ["  - None"]

        # [5] FINAL SUMMARY
        s_summary = []
        if res.get("errors"):
            s_summary.extend(f"  Error: {err}" for err in res["errors"])
        if res.get("failed_files") or (not res["is_healthy"] and not res.get("errors")):
            s_summary.append(
                f"  Verification failed for {len(res['failed_files'])} of {res['stats']['total']} files "
                f"({res['stats']['failed']} corrupted, {res['stats']['missing']} missing)"
            )
        elif res["is_healthy"]:
            s_summary.append(f"  All {res['stats']['total']} files passed verification")
        if res["orphans"]:
            s_summary.append(f"  Detected {len(res['orphans'])} orphaned file(s) not in manifest")

        content = [
            f"App ID:   {app_id}",
            f"AppName: {app_name or 'Unknown'}",
            f"Build ID: {build_id}",
            f"Time:    {res['metadata']['timestamp']}",
            f"Status:  {'HEALTHY' if res['is_healthy'] else 'UNHEALTHY'}",
            "",
            "[1] STATS",
            *s_stats,
            "",
            "[2] DETAILED LOG (Failures/Misses)",
            *s_log,
            "",
            "[3] FAILURE DETAILS",
            *s_fail,
            "",
            "[4] ORPHANED FILES",
            *s_orphan,
            "",
            "[5] FINAL SUMMARY",
            *s_summary,
        ]

        # Save to log file
        path = Path(game_build_dir) / "verification.log"
        save_text(path, content)
        logger.info(f"Generated verification report: {path}")
