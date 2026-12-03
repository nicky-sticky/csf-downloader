import asyncio
import logging
import shutil
import stat
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import aiohttp

from csf_downloader.core.manifest import is_valid_manifest_file
from csf_downloader.services.providers.base import ManifestProvider

logger = logging.getLogger(__name__)

# Timeout (seconds) for every external HTTP request.
HTTP_TIMEOUT: int = 20

# Manifest file extensions supported by provider
MANIFEST_EXTENSIONS = (".manifest", ".lua", ".vdf", ".acf")


class HubcapDBManifestProvider(ManifestProvider):
    """
    Steam manifest provider using HubcapDB v1 ZIP API.
    Retrieves manifests as a bundled ZIP and extracts them locally.
    Attributes:
        api_key: HubcapDB API key.
        needs_depots: Always False for this provider.
        base_url: Root API endpoint.
    """

    def __init__(self, download_path: str | Path | None, api_key: str | None = None) -> None:
        super().__init__(download_path, provider_id="hubcapdb")
        self.api_key = api_key
        self.needs_depots = False
        self.base_url = "https://hubcapmanifest.com/api/v1"

    async def harvest_appid(
        self,
        app_id: str | int,
        build_id: str | int | None,
        app_name: str | None,
        manifest_build_dir: str,
        **kwargs: object,
    ) -> list[str] | None:
        """
        Pull manifest data from HubcapDB v1 API.
        Args:
            app_id: Steam App ID.
            build_id: Steam Build ID.
            app_name: Steam App Name.
            manifest_build_dir: Location of game's build manifest files.
            **kwargs: Extra arguments.
        Returns:
            List of extracted filenames on success.
        """
        if not self.api_key:
            logger.debug(f"HubcapDB requested for App ID {app_id} but missing API key")
            return []

        # Endpoint returns a ZIP containing .manifest and .lua files
        url = f"{self.base_url}/manifest/{app_id}"
        headers = {"Authorization": f"Bearer {self.api_key}"}

        async with aiohttp.ClientSession() as session:
            for attempt in range(3):
                try:
                    async with session.get(
                        url, headers=headers, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
                    ) as response:
                        if response.status != 200:
                            logger.warning(f"HubcapDB ZIP API returned status {response.status} for App ID {app_id}")
                            return []

                        content = await response.read()
                        return self._extract_manifest_files(content, manifest_build_dir)

                except Exception as e:
                    logger.error(f"Failed to fetch manifest from HubcapDB (attempt {attempt + 1}/3): {e}")
                    if attempt < 2:
                        await asyncio.sleep(2**attempt)

            return []

    def _extract_manifest_files(self, zip_data: bytes, manifest_build_dir: str | Path) -> list[str] | None:
        """Extract manifest-related files from a zip archive."""
        manifest_build_dir = Path(manifest_build_dir)
        temp_dir = manifest_build_dir / "_temp_hubcapdb"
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
                        logger.warning(f"Skipping corrupt manifest from {self.provider_id} zip: {f.name}")
                        continue

                    dst_path = manifest_build_dir / f.name

                    try:
                        shutil.move(str(f), str(dst_path))
                        dst_path.chmod(stat.S_IWRITE)
                        extracted_files.append(f.name)
                    except Exception:
                        logger.debug(f"Failed to move {f.name}")

        except Exception as e:
            logger.error(f"Failed to extract HubcapDB manifest files from zip: {e}")
            return None
        finally:
            if temp_dir.is_dir():
                shutil.rmtree(temp_dir, ignore_errors=True)

        return extracted_files if extracted_files else None
