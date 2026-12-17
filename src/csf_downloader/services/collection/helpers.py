import contextlib
import logging
import os
import re
import shutil
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from csf_downloader.models import BuildState, DepotState, ManifestState

logger = logging.getLogger("csf_downloader.services.collection")

STATUS_YES = "Yes"
STATUS_NO = "No"
STATUS_MISSING = "Missing"
STATUS_HARVESTED = "Harvested"
STATUS_DOWNLOADED = "Downloaded"
STATUS_HEALTHY = "Healthy"
STATUS_UNHEALTHY = "Unhealthy"
STATUS_ARCHIVED = "Archived"
STATUS_ERROR = "Error"


def get_manifest_state(state: dict[str, Any]) -> ManifestState:
    """Extract manifest state dict strictly according to the nested schema."""
    if isinstance(state, dict):
        m = state.get("manifests")
        if isinstance(m, dict):
            return m  # type: ignore[return-value]
    return {"harvested": False, "healthy": None, "archived": None}


def get_depot_state(state: dict[str, Any]) -> DepotState:
    """Extract depot state dict strictly according to the nested schema."""
    if isinstance(state, dict):
        d = state.get("depots")
        if isinstance(d, dict):
            return d  # type: ignore[return-value]
    return {"downloaded": False, "healthy": None, "archived": None}


def archived_blocked(context: str, state: dict[str, Any]) -> bool:
    """True when a bulk job would write an archived dimension for this build."""
    m = get_manifest_state(state).get("archived") is True
    d = get_depot_state(state).get("archived") is True
    if context in ("harvest", "filter"):
        return m
    if context in ("download", "verify"):
        return d
    return False


def _handle_remove_readonly(func: Callable[..., Any], path: str | Path, exc_info_or_exc: Any) -> None:
    """Error handler for shutil.rmtree to handle read-only files on Windows/CIFS/Linux."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IWUSR)
        func(path)
    except Exception:
        pass


def safe_unlink(file_path: Path | str) -> bool:
    """Delete a single file, clearing read-only attributes if needed."""
    p = Path(file_path)
    try:
        p.unlink(missing_ok=True)
        return True
    except PermissionError:
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IWUSR)
            p.unlink(missing_ok=True)
            return True
        except Exception as e:
            logger.warning(f"Failed to unlink {p}: {e}")
            return False
    except Exception:
        return False


def safe_rmtree(dir_path: Path | str) -> bool:
    """
    Recursively delete a directory tree, clearing read-only attributes on CIFS/Samba/Linux.
    Falls back to a manual bottom-up walk if shutil.rmtree encounters issues.
    """
    p = Path(dir_path)
    if not p.exists():
        return True
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(p, onexc=_handle_remove_readonly)
        else:
            shutil.rmtree(p, onerror=_handle_remove_readonly)
    except Exception as e:
        logger.warning(f"shutil.rmtree failed for {p}: {e}")

    if p.exists():
        try:
            for root, dirs, files in os.walk(str(p), topdown=False):
                root_path = Path(root)
                for f in files:
                    fp = root_path / f
                    with contextlib.suppress(Exception):
                        fp.chmod(stat.S_IWRITE | stat.S_IWUSR)
                        fp.unlink()
                for d in dirs:
                    dp = root_path / d
                    with contextlib.suppress(Exception):
                        dp.rmdir()
            if p.is_dir():
                os.rmdir(str(p))
            elif p.is_file():
                safe_unlink(p)
        except Exception as e:
            logger.warning(f"Fallback walk failed for {p}: {e}")

    return not p.exists()


def clean_payload_dir(dir_path: Path, preserve_archived: bool = True) -> bool:
    """Delete all files and subdirectories in dir_path except .archived if preserve_archived is True."""
    if not dir_path.is_dir():
        return False
    for child in list(dir_path.iterdir()):
        if preserve_archived and child.name == ".archived":
            continue
        if child.is_dir():
            safe_rmtree(child)
        else:
            safe_unlink(child)
    if not preserve_archived or not (dir_path / ".archived").exists():
        try:
            if not any(dir_path.iterdir()):
                dir_path.rmdir()
        except OSError:
            pass
    return True


def read_log(log_path: str | Path) -> str | None:
    """Read a log file, returning its text or None on failure."""
    try:
        with open(log_path, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return None


def parse_log_name(log_text: str) -> str | None:
    """Extract app name from log text, or None if not found."""
    match = re.search(r"^AppName:\s+(.+)$", log_text, re.MULTILINE)
    return match.group(1).strip() if match else None


def parse_log_health(log_text: str) -> bool | None:
    """Extract health status from log text, or None if not found."""
    match = re.search(r"^Status:\s+(HEALTHY|UNHEALTHY)$", log_text, re.MULTILINE)
    return (match.group(1) == "HEALTHY") if match else None


def parse_depot_slug(game_slug: str) -> tuple[str | None, str]:
    """Extract app_id and name from a depot directory slug."""
    parts = game_slug.split("_")
    if len(parts) >= 2 and parts[-1].isdigit():
        return parts[-1], " ".join(parts[:-1]).title()
    return None, game_slug


def init_build_state(
    manifests: dict[str, Any] | None = None,
    depots: dict[str, Any] | None = None,
) -> BuildState:
    """Return a fresh build state dict with explicit defaults."""
    m_defaults = {"harvested": False, "healthy": None, "archived": None}
    d_defaults = {"downloaded": False, "healthy": None, "archived": None}
    if manifests:
        m_defaults.update(manifests)
    if depots:
        d_defaults.update(depots)
    return {
        "manifests": m_defaults,  # type: ignore[typeddict-item]
        "depots": d_defaults,  # type: ignore[typeddict-item]
    }


def apply_keep(path: Path, keep: bool) -> str:
    """Create or remove a .archived marker in a build directory; returns a status label."""
    p = Path(path)
    if keep:
        p.mkdir(parents=True, exist_ok=True)
        marker = p / ".archived"
        if marker.exists():
            return "already-archived"
        marker.touch()
        return "archived"
    if not p.is_dir():
        return "missing"
    marker = p / ".archived"
    if not marker.exists():
        return "not-archived"
    marker.unlink(missing_ok=True)
    try:
        if not any(p.iterdir()):
            p.rmdir()
    except OSError:
        pass
    return "unarchived"


def manifest_unhealthy_msg(app_name: str, a_id: str | None, b_id: str | None) -> str:
    """Build the skip warning for builds with an unhealthy manifest."""
    return (
        f"Skipping {app_name} ({a_id}), Build ID: {b_id} -> Manifest not healthy. "
        "(Run 'manifests harvest' or 'pull' first)"
    )


def resolve_manifest_status(info: dict[str, Any]) -> str:
    """Map build info flags to a human-readable manifest status label."""
    m = get_manifest_state(info)
    if m.get("archived") is True:
        return STATUS_ARCHIVED
    healthy = m.get("healthy")
    if healthy is True:
        return STATUS_HEALTHY
    if healthy is False:
        return STATUS_UNHEALTHY
    if m.get("harvested"):
        return STATUS_HARVESTED

    return STATUS_MISSING


def resolve_depot_status(info: dict[str, Any]) -> str:
    """Map build info flags to a human-readable depot status label."""
    d = get_depot_state(info)
    if d.get("archived") is True:
        return STATUS_ARCHIVED
    healthy = d.get("healthy")
    downloaded = d.get("downloaded")

    if healthy is True:
        return STATUS_HEALTHY
    if healthy is False and downloaded:
        return STATUS_UNHEALTHY
    if downloaded:
        return STATUS_DOWNLOADED

    return STATUS_MISSING


def print_summary(
    results: list[dict[str, Any]],
    verbose: bool = True,
    log_func: Any = None,
) -> None:
    """Log a formatted summary table for a batch operation."""
    if not results or not verbose:
        return

    output = log_func or logger.info
    header = f"{'key':<40} {'app_id':<10} {'build_id':<12} {'status':<10}"
    rows = [
        f"{r.get('key', 'Unknown'):<40} {r.get('app_id', '???'):<10} "
        f"{r.get('build_id', '???'):<12} {r.get('status', '???'):<10}"
        for r in results
    ]
    output("\n".join(["", header, "-" * 75, *rows, ""]))
