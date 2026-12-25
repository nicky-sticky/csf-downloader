import asyncio
import logging
import shutil
import stat
from abc import ABC, abstractmethod
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import aiohttp

from csf_downloader.core.manifest import is_valid_manifest_file

logger = logging.getLogger(__name__)

# Timeout (seconds) for every external HTTP request.
HTTP_TIMEOUT: int = 20

# Manifest file extensions supported by providers.
MANIFEST_EXTENSIONS = (".manifest", ".lua", ".vdf", ".acf")

# ZIP local file header magic; rejects HTML error pages served with 200 status.
ZIP_MAGIC = b"PK\x03\x04"


async def fetch_url_with_retry(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict[str, str] | None = None,
    provider_name: str = "provider",
    retries: int = 3,
) -> tuple[int, bytes] | None:
    """
    GET a URL with a bounded timeout and exponential backoff on transient errors.
    Args:
        session: Active aiohttp client session.
        url: Target URL.
        headers: Optional request headers.
        provider_name: Provider display name used in log messages.
        retries: Maximum number of attempts.
    Returns:
        Tuple of (status, body), or None when all attempts failed.
    """
    for attempt in range(retries):
        try:
            async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)) as response:
                return response.status, await response.read()
        except Exception as e:
            logger.error(f"Failed to fetch manifest from {provider_name} (attempt {attempt + 1}/{retries}): {e}")
            if attempt < retries - 1:
                await asyncio.sleep(2**attempt)

    return None


def extract_manifest_files(zip_data: bytes, manifest_build_dir: str | Path, provider_name: str) -> list[str] | None:
    """
    Extract manifest-related files from a zip archive into the build directory.
    Args:
        zip_data: Raw zip archive bytes.
        manifest_build_dir: Destination directory for extracted manifests.
        provider_name: Provider display name used in log messages.
    Returns:
        List of extracted filenames, or None when nothing valid was extracted.
    """
    manifest_build_dir = Path(manifest_build_dir)
    temp_dir = manifest_build_dir / f"_temp_{provider_name.lower()}"
    extracted_files = []

    try:
        with ZipFile(BytesIO(zip_data)) as archive:
            archive.extractall(temp_dir)

        for f in temp_dir.rglob("*"):
            if f.is_file():
                # Match the standard manifest extensions
                if not f.name.lower().endswith(MANIFEST_EXTENSIONS):
                    continue
                if f.suffix.lower() == ".manifest" and not is_valid_manifest_file(f):
                    logger.warning(f"Skipping corrupt manifest file from {provider_name} zip: {f.name}")
                    continue

                dst_path = manifest_build_dir / f.name

                try:
                    shutil.move(str(f), str(dst_path))
                    dst_path.chmod(stat.S_IWRITE)
                    extracted_files.append(f.name)
                except Exception:
                    logger.debug(f"Failed to move {f.name}")

    except Exception as e:
        logger.error(f"Failed to extract {provider_name} manifest files from zip: {e}")
        return None
    finally:
        if temp_dir.is_dir():
            shutil.rmtree(temp_dir, ignore_errors=True)

    return extracted_files if extracted_files else None


class ManifestProvider(ABC):
    """
    Base class for Steam manifest data providers.
    Defines the contract for App ID harvesting across different sources.
    Attributes:
        download_path: Local path for downloads.
        provider_id: Unique identifier for the provider.
        display_name: Human-readable provider name used in log messages.
        needs_depots: Whether the provider needs specific depot IDs.
    """

    display_name: str = "provider"

    def __init__(self, download_path: str | Path | None, provider_id: str | None = None) -> None:
        self.download_path: str | Path | None = download_path
        self.provider_id: str = provider_id or self.__class__.__name__.lower().replace("manifestprovider", "")
        self.needs_depots: bool = False

    @abstractmethod
    async def harvest_appid(
        self,
        app_id: str | int,
        build_id: str | int | None,
        app_name: str | None,
        manifest_build_dir: str,
        **kwargs: object,
    ) -> list[str] | None:
        """
        Download manifest data for a given App ID from provider.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            manifest_build_dir: Location of game's build manifest files.
            **kwargs: Provider-specific options.
        Returns:
            List of downloaded filenames.
        """
        pass
