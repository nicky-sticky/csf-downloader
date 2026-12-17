import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from csf_downloader.core.helpers import parse_csv_list
from csf_downloader.core.utils import save_text

logger = logging.getLogger(__name__)


class ManifestAuditor:
    """
    Analyzes Steam manifest data and aligns it with harvested metadata.
    Handles requisition checks, filter evaluation, and provider alignment.
    Attributes:
        filters: Active filter configuration.
    """

    def __init__(self, filters: dict[str, Any]) -> None:
        self.filters = filters

    def audit(
        self,
        app_id: str | int,
        build_id: str | int | None,
        app_name: str,
        meta: dict[str, Any],
        p_info: dict[str, Any],
        filter_engine: Callable[..., tuple[bool, str]],
        manifest_build_dir: str | Path,
        excludes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Perform a multi-stage discovery and alignment audit with explicit parameters.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            meta: Aggregated manifest metadata.
            p_info: Canonical Steam PICS info.
            filter_engine: Callback to evaluate depot filters.
            manifest_build_dir: Location of game's build manifest files.
            excludes: Optional mapping of ID -> Reason.
        Returns:
            Audit results containing stats and aligned manifest IDs.
        """
        a_id = str(app_id)
        b_id = str(build_id)
        p_info = p_info or {}

        res = self._init_results(app_id=a_id, build_id=b_id, app_name=app_name)

        # Identify all unique depots
        depotid_set = (
            set(meta.get("keys", {}).keys())
            | set(p_info.get("depots", {}).keys())
            | set(p_info.get("depot_configs", {}).keys())
            | set(meta.get("depots", {}).keys())
            | set(meta.get("extras", {}).keys())
            | {a_id}
        )
        depotids = sorted({d for d in depotid_set if d.isdigit()}, key=int)

        for depotid in depotids:
            pics_depots = p_info.get("depots", {})
            pics_configs = p_info.get("depot_configs", {})

            steam_mid = pics_depots.get(depotid)
            cfg = pics_configs.get(depotid, {})
            is_base = depotid == a_id
            is_req = bool(depotid in pics_depots or depotid in pics_configs or is_base)

            # Initialize depot record (Stage 1-4)
            res["depots"][depotid] = {
                # [1] Requisition
                "steam_mid": steam_mid,
                "cfg": cfg,
                "is_base": is_base,
                "is_req": is_req,
                "is_optional": False,
                # [2] Discovery
                "harvested_mid": None,
                "harvested_key": None,
                "sources": set(),
                # [3] Evaluation
                "is_incl": False,
                "is_excl": False,
                "reason": None,
                # [4] Provisioning
                "is_aligned": None,
                "is_keyed": False,
                "is_critical": False,
                "critical_reason": None,
            }

            # Stage 1: Requisition (Steam PICS Check)
            if is_req:
                self._step_requisition(depotid, res, steam_mid=steam_mid, cfg=cfg, is_base=is_base)

            # Stage 2: Discovery (Metadata Match)
            harvested_key = meta.get("keys", {}).get(depotid, {}).get("key")
            key_sources = meta.get("keys", {}).get(depotid, {}).get("sources", set())
            depot_sources = meta.get("depots", {}).get(depotid, {}).get("sources", set())
            all_sources = key_sources | depot_sources

            if harvested_key or all_sources or is_req:
                self._step_discovery(
                    depotid,
                    res,
                    sources=all_sources,
                    key_sources=key_sources,
                    manifest_sources=depot_sources,
                    harvested_key=harvested_key,
                    is_req=is_req,
                )

            # Stage 3: Evaluation (Filter Logic)
            harvested_mid = meta.get("depots", {}).get(depotid, {}).get("harvested_mid")
            res["depots"][depotid]["harvested_mid"] = harvested_mid

            if not (harvested_key or all_sources or steam_mid) and not is_req:
                continue

            is_excl, _reason = self._step_evaluation(
                depotid,
                res,
                filter_engine,
                steam_mid=steam_mid,
                harvested_mid=harvested_mid,
                harvested_key=harvested_key,
                cfg=cfg,
                is_base=is_base,
                is_req=is_req,
                excludes=excludes,
            )

            # Stage 4: Provisioning (Final Alignment)
            if not is_excl:
                self._step_provisioning(
                    depotid,
                    res,
                    meta,
                    harvested_mid=harvested_mid,
                    steam_mid=steam_mid,
                    sources=all_sources,
                    harvested_key=harvested_key,
                )

        is_empty = res["stats"].get("included", 0) == 0 and res["stats"].get("steam", 0) > 0
        is_healthy = bool(res["stats"].get("critical", 0) == 0 and not is_empty)
        res["is_empty"] = is_empty
        res["healthy"] = is_healthy

        self._generate_report(app_id, build_id, app_name, res, manifest_build_dir)
        return res

    # --- Internal Audit Steps ---

    def _init_results(self, app_id: str | int, build_id: str | int | None, app_name: str) -> dict[str, Any]:
        """Initialize a fresh audit results structure."""
        return {
            "healthy": False,
            "is_empty": False,
            "stats": {
                "steam": 0,
                "manifest": 0,
                "filtered": 0,
                "included": 0,
                "critical": 0,
            },
            "depots": {},
            "aligned_manifests": {},
            "excludes": {},
            "metadata": {
                "app_id": str(app_id),
                "app_name": app_name,
                "build_id": str(build_id),
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            },
        }

    def _step_requisition(
        self,
        depotid: str,
        results: dict[str, Any],
        steam_mid: str | None = None,
        cfg: dict[str, Any] | None = None,
        is_base: bool = False,
    ) -> None:
        """Analyze and log the requisition status from Steam PICS."""
        cfg = cfg or {}
        dlc_id = cfg.get("dlcappid")
        is_optional = is_base or (str(dlc_id) == depotid) or bool(dlc_id)

        results["depots"][depotid]["is_optional"] = is_optional
        results["stats"]["steam"] += 1

    def _step_discovery(
        self,
        depotid: str,
        results: dict[str, Any],
        sources: set[str] | None = None,
        key_sources: set[str] | None = None,
        manifest_sources: set[str] | None = None,
        harvested_key: str | None = None,
        is_req: bool = True,
    ) -> None:
        """Detect and log available manifests and keys for a depot."""
        results["depots"][depotid]["harvested_key"] = harvested_key
        results["depots"][depotid]["sources"] = sources or set()
        results["depots"][depotid]["key_sources"] = key_sources or set()
        results["depots"][depotid]["manifest_sources"] = manifest_sources or set()
        if sources:
            results["stats"]["manifest"] += 1

    def _step_evaluation(
        self,
        depotid: str,
        results: dict[str, Any],
        filter_engine: Callable[..., tuple[bool, str]],
        steam_mid: str | None = None,
        harvested_mid: str | None = None,
        harvested_key: str | None = None,
        cfg: dict[str, Any] | None = None,
        is_base: bool = False,
        is_req: bool = True,
        excludes: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        """Evaluate a depot against active filters and manual exclusions."""
        cfg = cfg or {}
        is_dlc_app = str(cfg.get("dlcappid")) == depotid

        # Perform authoritative evaluation
        is_excl, reason = filter_engine(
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

        entry = results["depots"][depotid]
        entry["is_excl"] = is_excl
        entry["reason"] = reason

        if not is_excl:
            results["stats"]["included"] += 1
            entry["is_incl"] = True
        else:
            results["stats"]["filtered"] += 1
            if excludes and str(depotid) in excludes:
                results["excludes"][str(depotid)] = reason

        return is_excl, reason

    def _step_provisioning(
        self,
        depotid: str,
        results: dict[str, Any],
        meta: dict[str, Any],
        harvested_mid: str | None = None,
        steam_mid: str | None = None,
        sources: set[str] | None = None,
        harvested_key: str | None = None,
    ) -> None:
        """Determine the optimal manifest ID and provider alignment."""
        entry = results["depots"][depotid]
        sources = sources or set()
        is_req = entry["is_req"]

        # 1. Alignment Detection
        is_aligned = bool(harvested_mid and (not steam_mid or harvested_mid == steam_mid))
        is_keyed = bool(harvested_key)

        entry["is_aligned"] = is_aligned
        entry["is_keyed"] = is_keyed

        # 2. Source Resolution
        depot_meta = meta.get("depots", {}).get(depotid, {})
        valid_file_sources = depot_meta.get("manifest_file_sources", {}).get(harvested_mid, set())
        corrupt_sources = depot_meta.get("corrupt_manifest_sources", {}).get(harvested_mid, set())

        if is_aligned:
            # Only consider sources that actually provided the specific aligned manifest ID
            id_map = depot_meta.get("manifest_id_map", {})
            valid_manifest_sources = id_map.get(harvested_mid, set())

            # Prefer providers with a verified binary .manifest file over LUA-only references
            alignment_candidates = valid_file_sources or valid_manifest_sources or sources

            best_source = (
                max(
                    sorted(alignment_candidates),
                    key=lambda s: self._get_priority_provider(
                        provider=s,
                        depotid=depotid,
                        harvested_key=harvested_key,
                        meta=meta,
                    ),
                )
                if alignment_candidates
                else ("steam" if is_req and not harvested_mid else "offline")
            )
            results["aligned_manifests"][depotid] = best_source

        # 3. Health Assessment (Critical Issues)
        is_misaligned = bool(steam_mid and harvested_mid and harvested_mid != steam_mid)
        is_missing_key = bool(is_req and not harvested_key)
        is_missing_manifest = bool(is_req and not harvested_mid)
        is_corrupt_manifest = bool(is_req and harvested_mid and not valid_file_sources and corrupt_sources)

        if is_misaligned or is_missing_key or is_missing_manifest or is_corrupt_manifest:
            entry["is_critical"] = True
            results["stats"]["critical"] += 1

            # De-register alignment if critical issue found
            if depotid in results["aligned_manifests"]:
                del results["aligned_manifests"][depotid]

            if is_misaligned:
                entry["critical_reason"] = "Misaligned ManifestID"
            elif is_missing_key:
                entry["critical_reason"] = "Missing Decryption Key"
            elif is_missing_manifest:
                entry["critical_reason"] = "Missing Manifest"
            else:
                entry["critical_reason"] = "Corrupt Manifest File"

    def _get_priority_provider(
        self,
        provider: str,
        depotid: str,
        harvested_key: str | None,
        meta: dict[str, Any],
    ) -> int:
        """Calculate the priority score for a provider/depot pairing."""
        key_sources = meta.get("keys", {}).get(depotid, {}).get("sources", set())
        has_key = bool(harvested_key and provider in key_sources)

        if provider == "hubcapdb" and harvested_key:
            has_key = True

        rank = {
            "manual": 4,
            "hubcapdb": 3,
            "ryuu": 3,
            "manifesthub": 2,
            "github": 1,
            "steam": 0,
        }.get(provider, 0)
        return (100 if has_key else 0) + rank

    # --- Report Generation ---

    def _generate_report(
        self,
        app_id: str | int,
        build_id: str | int | None,
        app_name: str,
        res: dict[str, Any],
        manifest_build_dir: str | Path,
    ) -> None:
        """Generate high-fidelity discovery.log based on audit results."""
        filter_lines = []
        ordered_keys = [
            "os",
            "arch",
            "lang",
            "include_license",
            "include_dlc",
            "include_extra",
            "include_no_ids",
            "include_no_keys",
        ]
        for key in ordered_keys:
            if key in self.filters:
                val = self.filters[key]
                val_str = ", ".join([str(x).lower() for x in val]) if isinstance(val, (list, set)) else str(val).lower()
                label = (
                    key.replace("_", " ")
                    .title()
                    .replace("Os", "OS")
                    .replace("Dlc", "DLC")
                    .replace("Extra", "Extras")
                    .replace("Ids", "IDs")
                )
                filter_lines.append(f"  - {label}: {val_str}")

        is_empty = res.get("is_empty", res["stats"].get("included", 0) == 0 and res["stats"].get("steam", 0) > 0)
        status_label = (
            "HEALTHY" if res.get("healthy", res["stats"].get("critical", 0) == 0 and not is_empty) else "UNHEALTHY"
        )

        filter_lines_str = "\n".join(filter_lines)
        content = [
            f"App ID:   {app_id}",
            f"AppName: {app_name}",
            f"Build ID: {build_id}",
            f"Time:    {res['metadata']['timestamp']}",
            f"Status:  {status_label}",
            "Active Filters:",
            f"{filter_lines_str}",
        ]

        if res.get("excludes"):
            content.append("Excluded Depots:")
            for d_id, reason in sorted(res["excludes"].items()):
                content.append(f"  - {d_id}: {reason}")
        content.append("")

        # Build section strings
        s_req, s_disc, s_eval, s_prov = [], [], [], []
        depotids = sorted(res["depots"].keys(), key=int)

        for d_id in depotids:
            ent = res["depots"][d_id]
            s_req.append(self._fmt_requisition(d_id, ent))
            if s_d := self._fmt_discovery(d_id, ent):
                s_disc.append(s_d)
            if s_e := self._fmt_evaluation(d_id, ent):
                s_eval.append(s_e)
            if s_p := self._fmt_provisioning(d_id, ent):
                s_prov.append(s_p)

        s_req_str = "\n".join(filter(None, s_req)) or "  - None"
        s_disc_str = "\n".join(filter(None, s_disc)) or "  - None"
        s_eval_str = "\n".join(filter(None, s_eval)) or "  - None"
        s_prov_str = "\n".join(filter(None, s_prov)) or "  - No Entries Produced"

        content.extend(
            [
                f"[1] REQUISITION (Steam PICS)\n{s_req_str}",
                f"\n[2] DISCOVERY (Manifests & Keys)\n{s_disc_str}",
                f"\n[3] EVALUATION (Active Filters)\n{s_eval_str}",
                f"\n[4] PROVISIONING (Final Alignment)\n{s_prov_str}",
                (
                    f"\n[5] FINAL SUMMARY\n"
                    f"  Steam Depots:                {res['stats']['steam']}\n"
                    f"  Manifest Depots:             {res['stats']['manifest']}\n"
                    f"  Filtered Depots:             {res['stats']['filtered']}\n"
                    f"  Final Depots to Download:    {res['stats']['included']}\n"
                    f"  CRITICAL Issue Depots:       {res['stats']['critical']}\n"
                ),
            ]
        )

        # Save to log file
        path = Path(manifest_build_dir) / "discovery.log"
        save_text(path, content)
        logger.info(
            f"Generated discovery report for {res['metadata']['app_name']} "
            f"({res['metadata']['app_id']}), Build ID: {res['metadata']['build_id']} -> {path}"
        )

    def _fmt_requisition(self, d_id: str, ent: dict[str, Any]) -> str | None:
        """Format the Requisition section for a depot."""
        if not ent["is_req"]:
            return None
        cfg = ent.get("cfg", {})
        tag = "[OPTIONAL]" if ent["is_optional"] else "[REQUIRED]"
        parts = []
        if ent["is_base"]:
            parts.append("License")
        else:
            if cfg.get("oslist"):
                parts.append(f"OS: {', '.join(parse_csv_list(cfg['oslist']))}")
            if cfg.get("osarch"):
                parts.append(f"Arch: {cfg['osarch']}")
            if cfg.get("dlcappid"):
                parts.append(f"DLC {cfg['dlcappid']}")
            if cfg.get("language"):
                parts.append(f"Lang: {cfg['language']}")
        text = f" [{' | '.join(parts)}]" if parts else ""
        return f"  Depot {d_id} {tag}{text}"

    def _fmt_discovery(self, d_id: str, ent: dict[str, Any]) -> str | None:
        """Format the Discovery section for a depot."""
        if not (ent["harvested_key"] or ent["sources"] or ent["is_req"]):
            return None

        tag = "[FOUND]" if ent["is_req"] else "[EXTRA]"
        if not ent["sources"]:
            tag = "[MISSING]" if ent["is_req"] else "[EXTRA]"
            text = " [Providers: None]" if ent["is_req"] else ""
        else:
            p_parts = []
            for src in sorted(ent["sources"]):
                labels = []
                labels.append("Has ID" if src in ent.get("manifest_sources", set()) else "NO ID")
                labels.append("Has Key" if src in ent.get("key_sources", set()) else "NO KEY")

                label = ", ".join(labels)
                p_parts.append(f"{src} ({label})")
            text = f" [Providers: {', '.join(p_parts)}]"
        return f"  Depot {d_id} {tag}{text}"

    def _fmt_evaluation(self, d_id: str, ent: dict[str, Any]) -> str | None:
        """Format the Evaluation section for a depot."""
        if not (ent["reason"] or ent["is_incl"]):
            return None

        if not ent["is_excl"]:
            parts = []
            cfg = ent.get("cfg", {})
            if ent["is_base"] or str(cfg.get("dlcappid")) == d_id or cfg.get("dlcappid"):
                parts.append("Include DLC: true")
            if not ent["is_req"] and self.filters.get("include_extras", self.filters.get("include_extra", False)):
                parts.append("Include Extras: true")
            if not (ent["steam_mid"] or ent["harvested_mid"]) and self.filters.get("include_no_ids"):
                parts.append("Include No IDs: true")
            if not ent["harvested_key"] and self.filters.get("include_no_keys"):
                parts.append("Include No Keys: true")
            text = f" [{' | '.join(parts)}]" if parts else ""
            return f"  Depot {d_id} [INCLUDED]{text}"
        else:
            return f"  Depot {d_id} [EXCLUDED] [{ent['reason']}]"

    def _fmt_provisioning(self, d_id: str, ent: dict[str, Any]) -> str | None:
        """Format the Provisioning section for a depot."""
        if ent["is_excl"]:
            return None

        mid = ent["steam_mid"] or ent["harvested_mid"]
        tag = "[ALIGNED]" if ent["is_aligned"] else "[UNALIGNED]"
        if ent["is_aligned"]:
            text = f"ManifestID: {mid} ({'Has Key' if ent['is_keyed'] else 'NO KEY'})"
        else:
            text = f"ManifestID: {mid or 'MISSING'}"
        return f"  Depot {d_id} {tag} [{text}]"
