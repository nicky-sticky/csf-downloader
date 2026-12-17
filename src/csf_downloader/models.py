from dataclasses import dataclass
from enum import StrEnum
from typing import Any, NotRequired, TypedDict

# --- Coercers ---


def _as_str(value: Any, default: str = "") -> str:
    """Coerce value to str, falling back to default when missing."""
    return str(value) if value is not None else default


def _as_int(value: Any, default: int = 0) -> int:
    """Coerce value to int, falling back to default when missing or invalid."""
    if value is not None:
        try:
            return int(value)
        except (ValueError, TypeError):
            pass
    return default


def _as_float(value: Any, default: float = 0.0) -> float:
    """Coerce value to float, falling back to default when missing or invalid."""
    if value is not None:
        try:
            return float(value)
        except (ValueError, TypeError):
            pass
    return default


def _as_bool(value: Any, default: bool = False) -> bool:
    """Coerce value to bool, falling back to default when missing."""
    if value is not None:
        if isinstance(value, bool):
            return value
        return str(value).lower() in ("true", "1", "yes", "on")
    return default


# --- File Config ---


@dataclass(frozen=True)
class FileConfig:
    """Default runtime configuration container."""

    max_concurrent_jobs: int = 3
    pending_queue_max: int = 8
    depot_download_dir: str = "./content/depots"
    harvested_manifest_dir: str = "./content/manifests"
    max_downloads: int = 4
    steam_username: str = ""
    steam_password: str = ""
    steam_remember_password: bool = False
    use_celery: bool = False
    file_lock_timeout: float = 30.0

    @classmethod
    def from_dict(cls, data: dict) -> "FileConfig":
        """Build a FileConfig from dictionary data, coercing values tolerantly."""
        return cls(
            max_concurrent_jobs=_as_int(data.get("max_concurrent_jobs"), 3),
            pending_queue_max=_as_int(data.get("pending_queue_max"), 8),
            depot_download_dir=_as_str(data.get("depot_download_dir"), "./content/depots"),
            harvested_manifest_dir=_as_str(data.get("harvested_manifest_dir"), "./content/manifests"),
            max_downloads=_as_int(data.get("max_downloads"), 4),
            steam_username=_as_str(data.get("steam_username"), ""),
            steam_password=_as_str(data.get("steam_password"), ""),
            steam_remember_password=_as_bool(data.get("steam_remember_password"), False),
            use_celery=_as_bool(data.get("use_celery"), False),
            file_lock_timeout=_as_float(data.get("file_lock_timeout"), 30.0),
        )


# --- Collection ---


class ManifestState(TypedDict, total=False):
    harvested: bool
    healthy: bool | None
    archived: bool | None


class DepotState(TypedDict, total=False):
    downloaded: bool
    healthy: bool | None
    archived: bool | None


class BuildState(TypedDict, total=False):
    """Per-build pipeline state within a collection entry."""

    manifests: ManifestState
    depots: DepotState


class CollectionEntry(TypedDict):
    """A single game entry in collection.json."""

    app_id: str
    app_name: str
    builds: dict[str, BuildState]


# --- Manifest Provider Credentials ---


class CredsFile(TypedDict):
    """API keys and provider enabled states in creds.json."""

    github_token: str
    manifesthub_api_key: str
    hubcapdb_api_key: str
    ryuu_api_key: str
    github_enabled: NotRequired[bool]
    manifesthub_enabled: NotRequired[bool]
    hubcapdb_enabled: NotRequired[bool]
    ryuu_enabled: NotRequired[bool]


# --- Exclusions ---


class ExcludesAppEntry(TypedDict, total=False):
    """Per-app exclusion section in excludes.json."""

    _appname: str
    common: dict[str, str]


# Top-level contract for excludes.json: the "global" exclusion set plus per-app-id
# sections (each per-app section follows the ExcludesAppEntry shape).
ExcludesFile = TypedDict("ExcludesFile", {"global": dict[str, str]}, total=False)


# --- Schedule ---


class ScheduleEntry(TypedDict, total=False):
    """A single named task entry in schedule.json."""

    task: str
    schedule: str
    kwargs: dict[str, Any]


class ScheduleFile(TypedDict):
    """Contract for schedule.json: maps entry names to ScheduleEntry shapes."""


# --- Aggregated Manifest Metadata ---


class KeyEntry(TypedDict, total=False):
    """Aggregated depot decryption key entry in manifest metadata."""

    key: str
    sources: set[str]


class TokenEntry(TypedDict, total=False):
    """Aggregated app token entry in manifest metadata."""

    token: str
    sources: set[str]


class DepotEntry(TypedDict, total=False):
    """Aggregated depot manifest entry in manifest metadata."""

    harvested_mid: str | int
    size: str
    sources: set[str]
    manifest_id_map: dict[str, set[str]]


class ExtraEntry(TypedDict, total=False):
    """Aggregated extra app-id entry in manifest metadata."""

    sources: set[str]


class ManifestMeta(TypedDict, total=False):
    """Aggregated metadata contract for harvested manifest files."""

    keys: dict[str, KeyEntry]
    tokens: dict[str, TokenEntry]
    depots: dict[str, DepotEntry]
    extras: dict[str, ExtraEntry]


# --- Job Lifecycle ---


class TaskStatus(StrEnum):
    """Job lifecycle states used across executors, scheduler, and the API."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
