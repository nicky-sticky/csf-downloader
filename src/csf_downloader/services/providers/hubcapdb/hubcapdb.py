import logging
from pathlib import Path

import aiohttp

from csf_downloader.services.providers.base import ManifestProvider, extract_manifest_files, fetch_url_with_retry

logger = logging.getLogger(__name__)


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
        self.display_name = "HubcapDB"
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
            logger.debug(f"{self.display_name} requested for App ID {app_id} but missing API key")
            return []

        # Endpoint returns a ZIP containing .manifest and .lua files
        url = f"{self.base_url}/manifest/{app_id}"
        headers = {"Authorization": f"Bearer {self.api_key}"}

        async with aiohttp.ClientSession() as session:
            result = await fetch_url_with_retry(session, url, headers=headers, provider_name=self.display_name)

        if result is None:
            return []
        status, content = result
        if status != 200:
            logger.warning(f"{self.display_name} API returned status {status} for App ID {app_id}")
            return []

        return extract_manifest_files(content, manifest_build_dir, self.display_name)
