import logging
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from csf_downloader.models import FileConfig

logger = logging.getLogger(__name__)

APP_VERSION = "1.0.0"
APP_ENV = os.getenv("APP_ENV", "dev").lower()

PROJECT_ROOT = Path(__file__).resolve().parents[3]

env_file = PROJECT_ROOT / ".env.prod" if APP_ENV == "prod" else PROJECT_ROOT / ".env"

if env_file.exists():
    load_dotenv(env_file)

CONFIG_TOML_PATH = PROJECT_ROOT / "config.toml"


def _parse_bool_env(val: str | None) -> bool:
    """Parse boolean environment values case-insensitively."""
    return (val or "").strip().lower() in ("1", "true", "yes", "on")


def _load_file_config() -> FileConfig:
    """Build the base FileConfig, applying optional config.toml values over dataclass defaults."""
    if not CONFIG_TOML_PATH.is_file():
        return FileConfig()

    try:
        raw = tomllib.loads(CONFIG_TOML_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"Failed to parse {CONFIG_TOML_PATH.name}; falling back to defaults: {e}")
        return FileConfig()

    return FileConfig.from_dict(raw)


@dataclass(frozen=True)
class Settings:
    """All runtime configuration settings, loaded from environment variables, config.toml, and defaults."""

    # Scheduling Boundaries
    max_concurrent_jobs: int
    pending_queue_max: int

    # Directories
    depot_download_dir: Path
    harvested_manifest_dir: Path

    # DepotDownloader Paths
    dd_libs_dir: Path
    dd_exe: Path
    dd_dll: Path

    # Download Config
    max_downloads: int

    # Credentials
    steam_username: str | None
    steam_password: str | None
    steam_remember_password: bool

    # Execution Mode
    use_celery: bool

    # Locking
    file_lock_timeout: float = 30.0

    @classmethod
    def load(cls, file: FileConfig | None = None) -> "Settings":
        """Build runtime settings: environment wins, then config.toml, then defaults."""
        file = file or _load_file_config()
        depot_dir_str = os.getenv("DEPOT_DOWNLOAD_DIR") or file.depot_download_dir
        harvested_dir_str = os.getenv("HARVESTED_MANIFEST_DIR") or file.harvested_manifest_dir

        dd_libs = Path(
            os.getenv("DEPOT_DOWNLOADER_PATH") or PROJECT_ROOT / "bin" / "DepotDownloaderMod" / "Release" / "net9.0"
        )

        return cls(
            max_concurrent_jobs=int(os.getenv("MAX_CONCURRENT_JOBS") or file.max_concurrent_jobs),
            pending_queue_max=int(os.getenv("PENDING_QUEUE_MAX") or file.pending_queue_max),
            depot_download_dir=Path(depot_dir_str),
            harvested_manifest_dir=Path(harvested_dir_str),
            dd_libs_dir=dd_libs,
            dd_exe=dd_libs / "DepotDownloaderMod.exe",
            dd_dll=dd_libs / "DepotDownloaderMod.dll",
            max_downloads=int(os.getenv("MAX_DOWNLOADS") or file.max_downloads),
            steam_username=os.getenv("STEAM_USERNAME") or (file.steam_username if file.steam_username else None),
            steam_password=os.getenv("STEAM_PASSWORD") or (file.steam_password if file.steam_password else None),
            steam_remember_password=_parse_bool_env(os.getenv("STEAM_REMEMBER_PASSWORD"))
            if "STEAM_REMEMBER_PASSWORD" in os.environ
            else file.steam_remember_password,
            use_celery=_parse_bool_env(os.getenv("USE_CELERY")) if "USE_CELERY" in os.environ else file.use_celery,
            file_lock_timeout=float(os.getenv("FILE_LOCK_TIMEOUT") or file.file_lock_timeout),
        )


settings: Settings = Settings.load()

# Global filter settings for manifest audits
FILTERS: dict[str, Any] = {
    "os": ["windows"],
    "arch": ["64"],
    "lang": ["english"],
    "include_license": False,
    "include_dlc": True,
    "include_extra": False,
    "include_no_ids": False,
    "include_no_keys": True,
}
